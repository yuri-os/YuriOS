"""Shared fixtures. The whole suite runs offline (SPEC §27): fake voice backends
(B2 §3), a fake tool runner, an in-memory MCP session,
and a VirtualClock for everything timed."""
from __future__ import annotations

import dotenv
import pytest

# Unpair the developer's `.env` from the suite, before anything can read it.
# `import litellm` calls `load_dotenv()`, which copies this machine's `.env` into
# `os.environ` for the rest of the process — so the test file that first reaches
# the brain hands every later one real values (CONTEXT_LENGTH, a live Telegram
# token…) through the environment, behind `Config(_env_file=None)`'s back. conftest
# is imported before any test module, and litellm binds the name at ITS import, so
# stubbing it here is what keeps the suite offline (SPEC §27) whatever order the
# files run in. (`.env` still reaches a Config that asks for it by path.)
dotenv.load_dotenv = lambda *a, **kw: False

from yurios.desktop.config import Config as VoiceConfig  # noqa: E402,F401 (re-export habit)
from yurios.world.avatar.controller import VrmController
from yurios.kernel.clock import VirtualClock
from yurios.world.config import Config
from yurios.world.tools.guard import Guard
from yurios.world.tools.timers import TimerBoard


def _no_default_env_file() -> None:
    """Make a bare `Config()` read no `.env` at all.

    pydantic-settings resolves `env_file=".env"` against the working directory,
    which for the suite is this checkout. A test that built `Config(data_dir=…)`
    and forgot `_env_file=None` silently took the developer's real values — and
    since the owner boundary asks a configured OWNER_TOKEN of loopback too, one
    set in that `.env` turned every such test's request into a 401. A Config
    that wants a file still names it with `_env_file=…`, which wins over this."""
    from yurios.app.config import Config as BaseConfig

    pending = [BaseConfig]
    while pending:
        cls = pending.pop()
        cls.model_config["env_file"] = None
        pending.extend(cls.__subclasses__())


_no_default_env_file()


@pytest.fixture(scope="session")
def _empty_installation(tmp_path_factory):
    return tmp_path_factory.mktemp("installation")


@pytest.fixture(autouse=True)
def fresh_park_gate():
    """Everything the card owns process-wide, reset per test.

    The door, the warm-pipeline claim and the shared backends are module
    singletons because four characters share one card; pytest is one process
    running hundreds of runtimes, so a gate a failed test left shut would
    silently hold every later one at the door, and a backend one test built
    would be handed to the next. Each test gets a clean card."""
    from yurios.app.providers.sentence_tf import reset_shared
    from yurios.forge.backends import reset_shared_backends
    from yurios.world.vram import reset_card, reset_shared_gate

    def _fresh() -> None:
        reset_shared_gate()
        reset_card()               # the card's warm-pipeline claim and its lock
        reset_shared_backends()    # …and the backends that would hold one
        reset_shared()             # in-process embedder cache (SPEC §2.4)

    _fresh()
    yield
    _fresh()


@pytest.fixture(autouse=True)
def no_lmstudio_neighbours(monkeypatch):
    """The VRAM parker asks LM Studio what else is loaded on the card
    (world/vram._lmstudio_neighbours). Offline (SPEC §27), the answer is
    "nothing" — a developer's running LM Studio must not decide whether a test
    parks. Tests about neighbours inject `LLMParker(neighbours=…)`."""
    monkeypatch.setattr("yurios.world.vram._lmstudio_neighbours",
                        lambda cfg, exclude: {})


@pytest.fixture(autouse=True)
def no_gpu_here(monkeypatch):
    """`GGUF_N_GPU_LAYERS=auto` (the default) and the YuriCore recommendation
    ask the machine's card (providers/gguf_fit.gpu: nvidia-smi, then torch) and
    llama.cpp's build. Offline, there is no card and no offload: a developer's
    GPU must not decide a test. Tests about the fit pass their own `GPU`, and
    tests/test_gguf_fit.py exercises `gpu()` itself through a fake nvidia-smi."""
    from yurios.app.providers import gguf, gguf_fit

    monkeypatch.setattr(gguf_fit, "gpu", lambda: None)
    # nor a developer's Radeon, read from /sys/class/drm
    monkeypatch.setattr(gguf_fit, "DRM", Path("/nonexistent/drm"))
    monkeypatch.setattr(gguf, "_gpu_offload", lambda: False)
    # where a stub load landed (§2.4) is that test's: never another's boot line
    monkeypatch.setattr(gguf, "_placements", {})


@pytest.fixture(autouse=True)
def no_model_servers(monkeypatch):
    """Her connection check (providers/reach.py, SPEC §31.5) asks real servers
    and can start real ones. Offline (SPEC §27), nothing answers and nothing
    starts: a developer's open LM Studio must not decide a test, and no test may
    launch `lms` or `ollama` on their machine. Tests about reaching a server
    pass their own transport and launcher."""
    import httpx

    def refuse(request):
        raise httpx.ConnectError("offline test suite", request=request)

    def no_launch(argv, env, detach):
        raise RuntimeError("the test suite starts no servers")

    monkeypatch.setattr("yurios.app.providers.reach.default_transport",
                        lambda: httpx.MockTransport(refuse))
    monkeypatch.setattr("yurios.app.providers.reach.default_launcher",
                        lambda: no_launch)


@pytest.fixture(autouse=True)
def no_desktop_notifications(monkeypatch):
    """`NOTIFY_ENABLED` is on by default (SPEC §18.4.4), so a host built from a
    bare `Config` starts a real NotifyChannel, and an `unheard` line in a test
    would put a real notification on the developer's desktop through
    `notify-send` or `osascript`. Offline (SPEC §27), this machine has neither: the
    channel takes its "not installed" branch and says so once. Tests about the
    renderer patch `shutil.which` themselves, which wins over this."""
    import shutil

    real = shutil.which

    def which(cmd, *args, **kwargs):
        return None if cmd in ("notify-send", "osascript") else real(cmd, *args, **kwargs)

    monkeypatch.setattr(shutil, "which", which)


@pytest.fixture(autouse=True)
def cache_elsewhere(tmp_path_factory, monkeypatch):
    """A host that starts its tray draws the app icon into `$XDG_CACHE_HOME/yurios`
    for its notifications (SPEC §45.6), and an AppImage launch writes thumbnails
    under `$XDG_CACHE_HOME/thumbnails`: neither may land in the developer's real
    `~/.cache`. One folder for the session, since the suite reads no cache."""
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path_factory.getbasetemp() / "xdg-cache"))


@pytest.fixture(autouse=True)
def installation_elsewhere(_empty_installation, monkeypatch):
    """Keep the CLI's idea of "the installation" off this machine's real one.

    `yurios` commands address the installation the package was installed from
    (daemon.install_root), not the working directory — on a developer's machine
    that is this checkout, with the `.env` conftest works so hard to keep out of
    the suite. A test that calls a command directly would write to it. So the
    suite points at an empty installation instead; a test that needs one with
    contents in it names its own with YURIOS_ROOT, and the two tests about
    finding the real one set or clear the variable themselves. It is deliberately
    not `tmp_path`: tests assert on what is and isn't in there.

    `cli.main` also *enters* the installation (it has to — see its last lines),
    and that chdir outlives the test. So the working directory is put back here
    for every test: monkeypatch restores the one it first saw at teardown. Left to
    each file's own `stay_put`, one that forgot sent every later test that opens a
    repo file by a relative path into that empty directory — which tests ran after
    it on the same worker was all that decided whether the suite was green.
    """
    monkeypatch.setenv("YURIOS_ROOT", str(_empty_installation))
    monkeypatch.chdir(Path.cwd())


@pytest.fixture
def clock() -> VirtualClock:
    return VirtualClock()


@pytest.fixture
def cfg(tmp_path) -> Config:
    return Config(
        # the developer's own `.env` (real API keys, tuned mind_* knobs) must
        # never leak into a test's idea of the code's defaults (SPEC §27)
        _env_file=None,
        tts_backend="fake", stt_backend="fake", vad_backend="fake",
        mask_latency=False, tools_backend="fake",
        selfie_backend="mock", selfie_dir=tmp_path / "selfies",
        vault_dir=tmp_path / "vault", db_path=tmp_path / "mvw.db",
        corpus_dir=tmp_path / "corpus", trace_dir=tmp_path / "traces",
        tool_log_dir=tmp_path / "tool-logs",
        upload_dir=tmp_path / "uploads",
        # The house's own files (selfie-prompts.yaml among them) live here; the
        # default `./data` would read the developer's real ones.
        data_dir=tmp_path / "data",
        # Whether her model can be shown a picture (§35) is a question you
        # answer by asking the provider, and the suite is offline — so it is
        # answered here with the documented override instead, which short-
        # circuits before any request. A test about pictures says `on`; the
        # probe itself is exercised over a MockTransport (test_pictures.py).
        chat_image_input="off",
        # channels stay off no matter what the machine's .env pairs (§10.5) —
        # the suite must never start a real adapter or touch a real API. The
        # doorbell is on by default (§18.4.4), so it is pinned off here too; a
        # test about it turns it on or builds its own NotifyChannel.
        telegram_bot_token="", telegram_chat_id="", notify_enabled=False)


@pytest.fixture
def allow_voice():
    """Voice integration tests opt in through the same controls as the owner."""
    def grant(client):
        path = "/api/house/activity"
        state = client.get(path).json()
        for row in state["characters"]:
            result = client.post(path, json={
                "boot_id": state["boot_id"], "revision": state["revision"],
                "id": row["id"], "token": row["token"],
                "mode": row["mode"], "allow": [*row["allow"], "voice"]})
            assert result.status_code == 200
            state = result.json()
    return grant


@pytest.fixture
def guard(cfg, clock) -> Guard:
    return Guard(rates_per_min={"set_timer": 6, "cancel_timer": 6, "play_music": 6,
                                "list_notes": 20},
                 log_dir=cfg.tool_log_dir, clock=clock)


@pytest.fixture
def timers(clock) -> TimerBoard:
    return TimerBoard(clock)


class SpyController(VrmController):
    """A VrmController that also journals every command for assertions."""

    def __init__(self):
        super().__init__()
        self.commands: list[dict] = []

    def _send(self, cmd, sticky=None):
        self.commands.append(cmd)
        super()._send(cmd, sticky=sticky)

    def kinds(self) -> list[str]:
        return [c["type"] for c in self.commands]


@pytest.fixture
def controller() -> SpyController:
    return SpyController()


class ScriptedChat:
    """A chat model whose stream yields one scripted token list per pass, and
    records the messages of every call — the tool loop's test double."""

    def __init__(self, passes: list[list[str]]):
        import asyncio
        self.passes = list(passes)
        self.calls: list[list[dict]] = []
        self.params: list[dict] = []          # each call's keyword arguments
        # fires when pass i starts streaming — lets a test time a barge-in
        self.pass_started = [asyncio.Event() for _ in passes]

    async def stream(self, messages, **params):
        import asyncio
        i = len(self.calls)
        self.calls.append([dict(m) for m in messages])
        self.params.append(dict(params))
        if i < len(self.pass_started):
            self.pass_started[i].set()
        tokens = self.passes[i] if i < len(self.passes) else []
        for tok in tokens:
            yield tok
            await asyncio.sleep(0)     # a real await point — cancellation lands here


class StubState:
    """The minimum of Build #1's AppState the tool loop touches."""

    def __init__(self, chat):
        self.chat = chat


def make_toolbrain(cfg, guard, timers, controller, chat, runner=None,
                   specs=None, selfies=None, research=None):
    """A ToolBrain over a stub state — unit tests drive _stream_with_tools
    directly; the full path is pinned in test_integration.py."""
    from yurios.world.brain import ToolBrain
    from yurios.world.tools.fakes import SPECS
    tb = ToolBrain(StubState(chat), cfg, guard=guard, timers=timers,
                   controller=controller, selfies=selfies, research=research)
    if runner is not None:
        tb.set_tools(runner, specs if specs is not None else list(SPECS))
    return tb


async def collect(agen) -> list[str]:
    return [t async for t in agen]


# ---- the mind's sim harness (SPEC §27) --------------------------------------
# A VirtualClock + the REAL brain (fake models) drive the real tick
# loop through simulated days in milliseconds. Signals in, trace records out.

import datetime  # noqa: E402
import shutil  # noqa: E402
import subprocess  # noqa: E402
import sys  # noqa: E402
from pathlib import Path  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
SIM_START = datetime.datetime(2026, 7, 6, 9, 0)     # a Monday morning, local


class FakeUtility:
    """Answers like a real utility model: empty partner ops, and a dumb but
    honest DREAM summary (keeps the lines someone flagged with 'remember').

    The §21.2 dream jobs get answers too, each recognisable enough that a test
    can assert the right prompt reached the model — a fake that returned the
    same string to every job would let two jobs swap prompts unnoticed."""

    async def complete(self, messages, **params):
        system = messages[0].get("content", "") if messages else ""
        low = system.lower()
        if "reviewing possible commitments" in low:
            import json
            payload = json.loads(messages[1].get("content", "{}"))
            candidates = payload.get("candidates", [])
            if not candidates:
                return '{"goal":null}'
            candidate = candidates[0]
            text = candidate.get("text", "")
            from yurios.mind.goals import promise_kind
            kind = promise_kind(text, str(candidate.get("provenance", "promise:")))
            return json.dumps({"goal": {
                "text": text, "kind": kind,
                "rationale": "the reply leaves this work unresolved",
                "success": "the stated work is completed",
                "candidates": [0],
            }})
        if "durable facts" in system:
            body = messages[1].get("content", "") if len(messages) > 1 else ""
            keep = [l.split("  ", 1)[-1] for l in body.splitlines()
                    if l.startswith("### ") and "remember" in l.lower()]
            return "\n".join(keep[:3])
        if "working note" in low:
            return "sat with it; noted one next step."
        if "diary entry" in low:
            return "A quiet one. The rain kept up all afternoon."
        if "taking stock of your own goals" in low:
            return "Two of these are the same thing. Do the sailing one first."
        if "want a picture of" in low:
            return "Sat by the window with the lamp low, chin on my hand."
        if "get ready what the message should carry" in low:
            # A reach-out's preparing step (§18.2c): nothing to fetch, so it
            # goes to the gate — the behaviour every scenario was written to.
            return "think nothing to get ready for this — ready to send"
        return '{"ops": []}'


class FakeEmbedder:
    """Deterministic bag-of-words hashing: texts sharing words land near each
    other, so retrieval order is meaningful offline (crc32, never hash() —
    which is salted per process)."""

    dim = 32

    def embed(self, texts):
        import re
        import zlib
        out = []
        for t in texts:
            v = [0.0] * self.dim
            for w in re.findall(r"[a-z0-9']+", (t or "").lower()):
                v[zlib.crc32(w.encode()) % self.dim] += 1.0
            out.append(v)
        return out


class CannedChat:
    """A chat model that answers every stream with the same line — enough for
    a mind that composes murmurs and reach-outs across simulated days."""

    def __init__(self, line: str = "[tender] Hey — how did it go?"):
        self.line = line
        self.calls: list[list[dict]] = []
        self.params: list[dict] = []          # each call's keyword arguments

    async def stream(self, messages, **params):
        self.calls.append([dict(m) for m in messages])
        self.params.append(dict(params))
        for tok in self.line.split(" "):
            yield tok + " "


class SpeakRecorder:
    """Runtime.speak_ambient's stand-in: records cues, answers per `connected`."""

    def __init__(self, clock):
        self.clock = clock
        self.connected = False
        self.calls: list[dict] = []

    async def __call__(self, cue: str, *, origin: str | None = None) -> bool:
        self.calls.append({"cue": cue, "ts": self.clock.now(),
                           "delivered": self.connected, "origin": origin})
        return self.connected


class PostRecorder:
    """Runtime.post_message's stand-in: the chat transcript, recorded."""

    def __init__(self, clock):
        self.clock = clock
        self.messages: list[dict] = []

    def __call__(self, role, text, *, image_url=None, proactive=False, **kw):
        # **kw absorbs the routing fields a late-arriving message carries back
        # (channel, client_id, selfie_id) — a recorder that rejected them would
        # fail on exactly the callers that need them most.
        # `image_url` is named here and so does NOT land in **kw: it has to be
        # put back by hand or the transcript records every picture as a blank
        # line, which is precisely the failure these tests exist to catch.
        entry = {"role": role, "text": text, "ts": self.clock.now(),
                 "proactive": proactive, **kw}
        if image_url is not None:
            entry["image_url"] = image_url
        self.messages.append(entry)
        return entry

    def proactive(self):
        return [m for m in self.messages if m["proactive"]]


@pytest.fixture(scope="session")
def _vault_template(tmp_path_factory):
    """The seeded Vault, built once for the run.

    Seeding is a subprocess and a `git init` — 0.7s, which is nothing once and
    two and a half minutes across the ~230 tests that each want a fresh one.
    The finished tree is 96 KB, so `seeded_vault` copies it in 0.02s instead and
    every test still gets a Vault of its own to write to. Deterministic from
    `soul-src/` alone: it reads no config and no environment, which is what makes
    building it once safe."""
    if not (ROOT / "soul-src" / "soul.yaml").exists():
        pytest.skip("soul-src missing")
    dst = tmp_path_factory.mktemp("vault-template") / "vault"
    r = subprocess.run([sys.executable, str(ROOT / "scripts" / "seed_vault.py"),
                        "--soul", str(ROOT / "soul-src"), "--vault", str(dst)],
                       capture_output=True, text=True, cwd=ROOT)
    assert r.returncode == 0, r.stderr
    return dst


@pytest.fixture
def open_vault_window(monkeypatch):
    """Let the Vault commit now rather than waiting out its day (SPEC §6.5).

    The Vault takes one history snapshot per `COMMIT_INTERVAL_S` — a day — so a
    freshly seeded one is inside its own window and a turn's writes land on
    disk without landing in `git log`. That is the shipped behaviour, and it is
    pinned in test_vault_commit_noise.py. A test that is about what *reaches
    history* asks for this fixture, and says by asking that the window is not
    the thing it is testing.
    """
    from yurios.app import vaultgit
    monkeypatch.setattr(vaultgit, "COMMIT_INTERVAL_S", 0)


@pytest.fixture
def seeded_vault(_vault_template, tmp_path):
    """A throwaway Vault seeded from the SOUL — the new-user path.

    A copy of the session template, `.git` and all: her whole mind is a folder,
    so copying the folder is the same thing seeding it produced."""
    dst = tmp_path / "vault"
    shutil.copytree(_vault_template, dst, symlinks=True)
    return dst


class MindRig:
    def __init__(self, mind, clock, speak, post, timers, controller, chat):
        self.mind = mind
        self.clock = clock
        self.speak = speak
        self.post = post
        self.timers = timers
        self.controller = controller
        self.chat = chat

    def say(self, text: str, reply: str = "Mm. I'm here.", *,
            tool_outcomes: list[dict] | None = None) -> None:
        """One committed exchange, as the forked voice route tees it."""
        self.mind.bus.post("user_message", {"text": text}, source="voice")
        self.mind.bus.post("turn_committed", {
            "text": text, "reply": reply,
            "tool_outcomes": tool_outcomes or []},
                           source="voice")

    def proactive_messages(self):
        out = [m for m in self.post.proactive()]
        out += [c for c in self.speak.calls
                if c["delivered"] and "reach out" in c["cue"]]
        return out


class ScriptedUtility:
    """A utility model that answers goal-work steps from a script, and hands
    everything else to `FakeUtility`.

    Goal work is one utility call that may emit one structured intent
    (mind/hands.py), so scripting *that* line is how a test drives a
    mind-initiated tool call without a model. Everything else the loop asks for
    — the dream jobs, the partner ops — still gets the honest fake, or one
    night's consolidation would break every hands test."""

    def __init__(self, *lines: str, muse: tuple[str, ...] = (),
                 handed: tuple[str, ...] = ()):
        self.lines = list(lines)
        #: …and her free time (mind/muse.py, SPEC §22.7), scripted apart so a
        #: test can say what a sitting decides without spending a goal line.
        self.muse = list(muse)
        #: …and a sitting with a document you handed her (mind/handed.py, §34.6).
        self.handed = list(handed)
        self.calls: list[list[dict]] = []
        self.fallback = FakeUtility()

    async def complete(self, messages, **params):
        self.calls.append([dict(m) for m in messages])
        system = (messages[0].get("content", "") if messages else "").lower()
        # A task's working step, or a reach-out's preparing one (§18.2c): the
        # same kind of call, the same script.
        if self.lines and ("advancing one of your own goals" in system
                           or "get ready what the message should carry" in system):
            return self.lines.pop(0)
        if "this is your free time" in system and self.muse:
            return self.muse.pop(0)
        if "handed you a document" in system and self.handed:
            return self.handed.pop(0)
        return await self.fallback.complete(messages, **params)


def make_mind(cfg, vault, clock=None, *, chat=None, seed=7,
              utility=None, tools=None, specs=None, bus=None,
              park_gate=None) -> MindRig:
    """The real ToolBrain (fake models) + the real MindLoop, on a VirtualClock.

    `tools` wires a ToolRunner onto the brain the way `Runtime.start_async`
    does, which is what her own hands need to exist at all (mind/hands.py reads
    the runner off the brain). Left out, she is handless — the shipped default,
    and what every test written before the hands assumes.

    `bus` hands a second mind the *same* queue, which is what a loop switched
    off and on again gets: a rebuilt MindLoop on a SignalBus that never went
    away. Left out, each rig gets its own, which is what a restart gets."""
    from yurios.world.brain import ToolBrain
    from yurios.kernel.hub import EventHub
    from yurios.world.tools.guard import Guard
    from yurios.world.tools.timers import TimerBoard

    from yurios.mind.loop import MindLoop
    from yurios.mind.signals import SignalBus

    clock = clock or VirtualClock(start=SIM_START.timestamp())
    cfg = cfg.model_copy(update={
        "vault_dir": vault, "embed_dim": FakeEmbedder.dim, "mind_seed": seed,
        "corpus_dir": vault.parent / "corpus",
        "trace_dir": vault.parent / "traces",
        "tool_log_dir": vault.parent / "tool-logs"})
    chat = chat or CannedChat()
    guard = Guard(rates_per_min={}, log_dir=cfg.tool_log_dir, clock=clock)
    timers = TimerBoard(clock)
    controller = SpyController()
    brain = ToolBrain.build(cfg, guard=guard, timers=timers,
                            controller=controller, chat_model=chat,
                            utility_model=utility or FakeUtility(),
                            embedder=FakeEmbedder())
    if tools is not None:
        from yurios.world.tools.fakes import SPECS
        brain.set_tools(tools, list(SPECS) if specs is None else specs)
    speak = SpeakRecorder(clock)
    post = PostRecorder(clock)
    mind = MindLoop(cfg, clock, bus=bus or SignalBus(clock), brain=brain,
                    controller=controller, timers=timers, hub=EventHub(),
                    speak=speak, post_message=post, park_gate=park_gate)
    return MindRig(mind, clock, speak, post, timers, controller, chat)


async def run_mind(rig: MindRig, *, hours: float,
                   max_ticks: int = 4000) -> list[dict]:
    """Advance the sim: tick → advance virtual time by the regulated cadence.
    Days of behaviour, checkable in seconds (SPEC §27)."""
    end = rig.clock.now() + hours * 3600
    traces = []
    while rig.clock.now() < end and len(traces) < max_ticks:
        traces.append(await rig.mind.tick())
        rig.clock.advance(max(rig.mind.cadence(), 1.0))
        rig.timers.poll()                   # countdowns land before the next tick
    return traces
