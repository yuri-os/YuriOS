"""Supervised headless Node world-host lifecycle manager (SPEC §40.4).

Patterned on ``yurios/daemon.py`` and the §7.2 non-blocking MCP spawn rule:

- Startup is kicked off asynchronously and NEVER awaited inside a host lifecycle
  or HTTP route handler.
- View and host tokens pass strictly over child stdin (``--token-stdin``), never
  argv or environment variables.
- Concurrent running worlds are capped by ``MAX_RUNNING_WORLDS``.
- Unexpected exits restart with widening backoff and halt in visible ``CRASHED``
  state on a crash loop, without touching any character runtime.
- Live world state and async creation jobs publish on one house-level ``EventHub``
  served by ``GET /api/worlds/events``.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import secrets
import shutil
import signal
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Protocol

from yurios.kernel.clock import Clock
from yurios.kernel.hub import EventHub

from .connector import HostConnector
from .models import ClockMode, WorldJob, WorldRecord, WorldState, WorldStatus, new_world_id
from .proxy import InputLeaseManager
from .registry import (
    PRESET_BY_ID,
    WorldRegistry,
    build_tower_layout,
    expand_tower_units,
    follow_preset,
    read_scene_units,
    scaffold_world_project,
)

log = logging.getLogger("sim.supervisor")

MIN_NODE_VERSION = (22, 18, 0)
BACKOFF_STEPS_S: tuple[float, ...] = (1.0, 2.0, 5.0, 10.0, 20.0)
MAX_RAPID_CRASHES = 5
CRASH_WINDOW_S = 120.0
READY_TIMEOUT_S = 30.0


class WorldCapacityError(RuntimeError):
    """Raised when starting a world would exceed ``MAX_RUNNING_WORLDS``."""


class WorldRunner(Protocol):
    """Running world instance abstraction (real Node process or ``FakeWorld``)."""
    port: int
    view_token: str
    host_token: str

    async def start(self) -> dict[str, Any]: ...
    async def send(self, message: dict[str, Any]) -> None: ...
    async def save_now(self, *, timeout_s: float = 5.0) -> bool: ...
    async def wait_exit(self) -> int: ...
    async def stop(self) -> None: ...


RunnerFactory = Callable[
    [WorldRecord, Path, Path, Callable[[dict[str, Any]], None]],
    WorldRunner,
]


def _parse_node_version(raw: str) -> tuple[int, int, int] | None:
    match = re.match(r"^v?(\d+)\.(\d+)\.(\d+)", raw.strip())
    if not match:
        return None
    return int(match.group(1)), int(match.group(2)), int(match.group(3))


def _node_version_of(node_bin: str) -> tuple[int, int, int] | None:
    try:
        out = subprocess.check_output(
            [node_bin, "--version"], text=True, timeout=5, stderr=subprocess.DEVNULL
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return _parse_node_version(out)


def _node_ok(version: tuple[int, int, int] | None) -> bool:
    if version is None:
        return False
    return (version[0] == 22 and version[1] >= 18) or version[0] > 22


def resolve_node_bin(configured: str = "") -> str | None:
    """Locate a Node >=22.18 binary even under a non-interactive daemon PATH (SPEC §40.4)."""
    candidates: list[str] = []
    for raw in (configured, os.environ.get("YURIOS_NODE_BIN", "")):
        if raw and raw.strip():
            candidates.append(raw.strip())
    which = shutil.which("node")
    if which:
        candidates.append(which)
    nvm_dir = Path(os.environ.get("NVM_DIR") or (Path.home() / ".nvm")) / "versions" / "node"
    if nvm_dir.is_dir():
        versions = sorted(nvm_dir.glob("v*/bin/node"), reverse=True)
        candidates.extend(str(p) for p in versions)
    for common in ("/usr/local/bin/node", "/usr/bin/node"):
        candidates.append(common)

    seen: set[str] = set()
    for candidate in candidates:
        if candidate in seen:
            continue
        seen.add(candidate)
        p = Path(candidate)
        if not p.is_absolute() or not p.is_file():
            continue
        if p.name.lower() not in ("node", "node.exe") and not p.name.lower().startswith("node-"):
            continue
        if _node_ok(_node_version_of(candidate)):
            return candidate
    return None


class NodeWorldRunner:
    """Real supervised Node child running ``engine/packages/world-host/src/cli.ts``."""

    def __init__(
        self,
        record: WorldRecord,
        *,
        project_dir: Path,
        autosave_path: Path,
        engine_dir: Path,
        library_dir: Path,
        node_bin: str,
        clock: Clock,
        on_message: Callable[[dict[str, Any]], None],
    ) -> None:
        self.record = record
        self.project_dir = project_dir
        self.autosave_path = autosave_path
        self.engine_dir = engine_dir
        self.library_dir = library_dir
        self.node_bin = node_bin
        self._clock = clock
        self._on_message = on_message
        self.view_token = secrets.token_urlsafe(32)
        self.host_token = secrets.token_urlsafe(32)
        self.port = 0
        self._proc: asyncio.subprocess.Process | None = None
        self._connector: HostConnector | None = None
        self._stopping: asyncio.Future[None] | None = None
        self._stderr_lines: list[str] = []
        self._stderr_task: asyncio.Task[None] | None = None
        # Set when `/host` drops while the process may still be alive (SPEC §40.4):
        # a world nobody can talk to is down, whatever its process table says.
        self._lost = asyncio.Event()
        #: Grace window after `/host` drops to see if the child actually exited.
        self._lost_exit_grace_s: float = 0.05
        #: Why `wait_exit` returned, when it was not the process exiting.
        self.exit_reason: str | None = None

    async def start(self) -> dict[str, Any]:
        cli_path = self.engine_dir / "packages" / "world-host" / "src" / "cli.ts"
        if not cli_path.is_file():
            raise FileNotFoundError(f"world-host CLI missing: {cli_path}")

        args = [
            self.node_bin,
            str(cli_path),
            "--project", str(self.project_dir),
            "--scene", self.record.scene,
            "--library", str(self.library_dir),
            "--save", str(self.autosave_path),
            "--asset-base", f"/worlds/{self.record.id}/world/",
            "--persona-bound",
            "--token-stdin",
            "--port", "0",
        ]
        # Never leak tokens in argv or environment variables (SPEC §40.4).
        env = {k: v for k, v in os.environ.items() if k != "YURI3D_VIEW_TOKEN"}
        self._proc = await asyncio.create_subprocess_exec(
            *args,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=str(self.engine_dir),
            env=env,
        )
        assert self._proc.stdin is not None
        assert self._proc.stdout is not None
        assert self._proc.stderr is not None

        token_line = json.dumps({"viewToken": self.view_token, "hostToken": self.host_token}) + "\n"
        self._proc.stdin.write(token_line.encode("utf-8"))
        await self._proc.stdin.drain()
        self._proc.stdin.close()

        self._stderr_task = asyncio.create_task(
            self._drain_stderr(), name=f"world-stderr-{self.record.id}"
        )
        try:
            raw_line = await asyncio.wait_for(self._proc.stdout.readline(), timeout=READY_TIMEOUT_S)
        except asyncio.TimeoutError as exc:
            await self.stop()
            raise RuntimeError("world-host timed out waiting for ready line") from exc

        if not raw_line:
            code = await self._proc.wait()
            tail = " | ".join(self._stderr_lines[-4:])
            raise RuntimeError(f"world-host exited ({code}) before ready: {tail}")

        try:
            ready = json.loads(raw_line.decode("utf-8"))
        except json.JSONDecodeError as exc:
            await self.stop()
            raise RuntimeError(f"world-host printed non-JSON ready line: {raw_line!r}") from exc

        port = int(ready.get("port", 0))
        if port <= 0:
            await self.stop()
            raise RuntimeError(f"world-host reported invalid port: {ready!r}")
        self.port = port

        # Keep draining stdout so child never blocks on a full pipe.
        asyncio.create_task(self._drain_stdout(), name=f"world-stdout-{self.record.id}")

        self._connector = HostConnector(
            self.record.id,
            self.port,
            self.host_token,
            clock=self._clock,
            clock_mode=self.record.clock_mode,
            fixed_hour=self.record.fixed_hour,
            persona_bound=True,
            on_message=self._on_message,
            on_disconnect=self._lost.set,
        )
        return await self._connector.connect(timeout_s=10.0)

    async def send(self, message: dict[str, Any]) -> None:
        if self._connector is not None:
            await self._connector.send(message)

    async def save_now(self, *, timeout_s: float = 5.0) -> bool:
        if self._connector is None:
            return False
        return await self._connector.save_now(timeout_s=timeout_s)

    async def set_clock(self, mode: ClockMode, fixed_hour: float) -> None:
        if self._connector is not None:
            await self._connector.set_clock(mode, fixed_hour)

    async def wait_exit(self) -> int:
        """Until the process exits — or `/host` is lost, which the supervisor
        treats the same way: stop what is left of it and restart (SPEC §40.4)."""
        if self._proc is None:
            return 0
        exited = asyncio.ensure_future(self._proc.wait())
        lost = asyncio.ensure_future(self._lost.wait())
        try:
            done, _ = await asyncio.wait({exited, lost}, return_when=asyncio.FIRST_COMPLETED)
            if exited in done:
                return exited.result()
            # Socket FIN often arrives milliseconds before SIGCHLD when a child
            # crashes; give `_proc.wait()` a brief grace window so real crashes
            # still report their exit code instead of "lost its /host connection".
            if self._lost_exit_grace_s > 0:
                try:
                    return await asyncio.wait_for(asyncio.shield(exited), timeout=self._lost_exit_grace_s)
                except asyncio.TimeoutError:
                    pass
            self.exit_reason = "lost its /host connection"
            return -1
        finally:
            pending = [fut for fut in (exited, lost) if not fut.done()]
            for fut in pending:
                fut.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)

    async def stop(self) -> None:
        """Save, then end the process. Callers that overlap share one stop.

        A stop from outside ends the process, which wakes `_supervise`, which stops
        its runner too. Run twice, the second found `/host` already closed and said
        "stopped without a final save" on every ordinary stop, straight after the
        save it had just been told about. A later call is a new stop, because one that
        came while the process was still being spawned had nothing yet to end."""
        if self._stopping is None or self._stopping.done():
            self._stopping = asyncio.ensure_future(self._stop())
        await asyncio.shield(self._stopping)      # one caller's cancel is not the others'

    async def _stop(self) -> None:
        if self._connector is not None:
            why = "the world-host did not confirm it"
            try:
                saved = await self._connector.save_now(timeout_s=3.0)
            except Exception as e:  # noqa: BLE001 — a failed save never blocks a stop
                saved, why = False, str(e) or type(e).__name__
            if not saved:
                log.warning("world %s stopped without a final save (%s); it opens next "
                            "time from its last autosave", self.record.id, why)
        # Signal first, hang up after (SPEC §40.5): on SIGTERM the world-host sends
        # `lifecycle.world_closing` down `/host` before it exits, and a connector
        # already closed would drop the one notice that tells her minds it went.
        if self._proc is not None and self._proc.returncode is None:
            try:
                self._proc.terminate()
                await asyncio.wait_for(self._proc.wait(), timeout=5.0)
            except asyncio.TimeoutError:
                self._proc.kill()
                await self._proc.wait()
            except ProcessLookupError:
                pass
        if self._connector is not None:
            await self._connector.close()
            self._connector = None
        if self._stderr_task is not None and not self._stderr_task.done():
            self._stderr_task.cancel()
            try:
                await self._stderr_task
            except (asyncio.CancelledError, Exception):
                pass

    async def _drain_stderr(self) -> None:
        assert self._proc is not None and self._proc.stderr is not None
        try:
            while True:
                line = await self._proc.stderr.readline()
                if not line:
                    break
                text = line.decode("utf-8", errors="replace").rstrip()
                if text:
                    self._stderr_lines.append(text)
                    if len(self._stderr_lines) > 40:
                        self._stderr_lines.pop(0)
                    log.debug("world %s stderr: %s", self.record.id, text)
        except asyncio.CancelledError:
            raise

    async def _drain_stdout(self) -> None:
        assert self._proc is not None and self._proc.stdout is not None
        try:
            while await self._proc.stdout.readline():
                pass
        except asyncio.CancelledError:
            raise


@dataclass(slots=True)
class RunningTarget:
    """Connection target for HTTP and WebSocket proxies."""
    world_id: str
    port: int
    view_token: str
    lease: InputLeaseManager


class _WorldSlot:
    def __init__(self, record: WorldRecord) -> None:
        self.record = record
        self.state: WorldState = "STOPPED"
        self.last_notified_state: WorldState | None = None
        self.runner: WorldRunner | None = None
        self.task: asyncio.Task[None] | None = None
        self.stop_requested = False
        self.error: str | None = None
        self.session: str | None = None
        self.tick = 0
        self.time_of_day: float | None = None
        self.weather: str | None = None
        self.active_views = 0
        self.units: list[str] = []
        self.residents: list[str] = []
        self.crash_times: list[float] = []
        self.lease = InputLeaseManager()
        #: Its scene was rewritten on disk while it ran (new tower units): the next
        #: resident sync reloads it first, so a new unit exists before anyone moves in.
        self.scene_stale = False
        #: Waiting on the engine's answer to one `scene.reload` (SPEC §40.7).
        self.scene_waiter: asyncio.Future[bool] | None = None


async def _end_process_group(proc: asyncio.subprocess.Process, *, grace: float = 5.0) -> None:
    """End a child started in its own session, and what it started: SIGTERM, then
    SIGKILL for one that hasn't gone within `grace` seconds."""
    def send(*, force: bool) -> None:
        try:
            if os.name == "posix":
                os.killpg(proc.pid, signal.SIGKILL if force else signal.SIGTERM)
            elif force:
                proc.kill()
            else:
                proc.terminate()
        except ProcessLookupError:
            pass

    if proc.returncode is not None:
        return
    send(force=False)
    try:
        await asyncio.wait_for(proc.wait(), timeout=grace)
    except asyncio.TimeoutError:
        send(force=True)
        await proc.wait()


class WorldSupervisor:
    """Owns all worlds on a YuriOS host: registry, supervision, leases, jobs, and house EventHub."""

    def __init__(
        self,
        registry: WorldRegistry,
        *,
        engine_dir: Path,
        library_dir: Path | None = None,
        max_running_worlds: int = 2,
        clock: Clock | None = None,
        hub: EventHub | None = None,
        node_bin: str = "",
        runner_factory: RunnerFactory | None = None,
        backoff_steps_s: tuple[float, ...] = BACKOFF_STEPS_S,
        max_rapid_crashes: int = MAX_RAPID_CRASHES,
        crash_window_s: float = CRASH_WINDOW_S,
    ) -> None:
        self.registry = registry
        self.engine_dir = Path(engine_dir).resolve()
        self.library_dir = Path(library_dir).resolve() if library_dir else (self.engine_dir / "examples" / "m0-fixture").resolve()
        self.max_running_worlds = max(1, int(max_running_worlds))
        self.clock = clock or Clock()
        self.hub = hub or EventHub()
        self._configured_node_bin = node_bin
        self._runner_factory = runner_factory
        self._backoff_steps = backoff_steps_s
        self._max_rapid_crashes = max_rapid_crashes
        self._crash_window_s = crash_window_s
        self._slots: dict[str, _WorldSlot] = {}
        self._jobs: dict[str, WorldJob] = {}
        self._job_tasks: set[asyncio.Task[None]] = set()
        self._message_listeners: list[Callable[[str, dict[str, Any]], None]] = []
        self._state_listeners: list[Callable[[str, WorldState], None]] = []
        self._sync_slots()

    def add_message_listener(
        self,
        callback: Callable[[str, dict[str, Any]], None],
    ) -> Callable[[], None]:
        """Subscribe to raw ``host-v1`` engine->host messages across all worlds."""
        self._message_listeners.append(callback)
        return lambda: self._message_listeners.remove(callback) if callback in self._message_listeners else None

    def add_state_listener(
        self,
        callback: Callable[[str, WorldState], None],
    ) -> Callable[[], None]:
        """Subscribe to world lifecycle state transitions (`STARTING`/`RUNNING`/`STOPPED`/`CRASHED`)."""
        self._state_listeners.append(callback)
        return lambda: self._state_listeners.remove(callback) if callback in self._state_listeners else None

    async def send_to_world(self, world_id: str, message: dict[str, Any]) -> bool:
        """Send one validated ``host-v1`` message to a running World (SPEC §40.4)."""
        slot = self._slots.get(world_id)
        if slot is None or slot.state != "RUNNING" or slot.runner is None:
            return False
        await slot.runner.send(message)
        return True

    def units_for_world(self, world_id: str) -> list[str]:
        """Return known unit IDs for a world (live welcome list, else scene JSON)."""
        slot = self._slots.get(world_id)
        if slot is not None and slot.units:
            return list(slot.units)
        record = self.registry.get(world_id)
        if record is None:
            return []
        project_dir = self.registry.project_dir(world_id)
        return [str(u["id"]) for u in read_scene_units(project_dir, record.scene)]

    def ensure_unit_capacity(self, world_id: str, min_units: int) -> list[str]:
        """Auto-expand residential tower units when assigned residents exceed current capacity (SPEC §40.7)."""
        record = self.registry.require(world_id)
        project_dir = self.registry.project_dir(world_id)
        node_bin = resolve_node_bin(self._configured_node_bin) or ""
        units = expand_tower_units(
            project_dir,
            scene_id=record.scene,
            min_units=min_units,
            engine_dir=self.engine_dir,
            node_bin=node_bin,
        )
        slot = self._slots.get(world_id)
        if slot is not None and units:
            if set(units) - set(slot.units) and slot.state == "RUNNING":
                slot.scene_stale = True
            slot.units = list(units)
        return units

    async def reload_scene(self, world_id: str, *, timeout_s: float = 30.0) -> bool:
        """Have a running World re-read its scene from disk, as a live edit, and
        wait for it to say it did (`lifecycle.scene_changed`) — SPEC §40.7."""
        slot = self._slots.get(world_id)
        if slot is None or slot.runner is None or slot.state != "RUNNING":
            return False
        waiter: asyncio.Future[bool] = asyncio.get_running_loop().create_future()
        slot.scene_waiter = waiter
        try:
            await slot.runner.send({"type": "scene.reload"})
            return await asyncio.wait_for(asyncio.shield(waiter), timeout=timeout_s)
        except (asyncio.TimeoutError, Exception):
            log.warning("world %s: scene reload did not complete", world_id, exc_info=True)
            return False
        finally:
            if slot.scene_waiter is waiter:
                slot.scene_waiter = None

    async def flush_scene(self, world_id: str) -> bool:
        """Reload a running World's scene if it was rewritten under it. True when
        there was nothing to do or the reload landed."""
        slot = self._slots.get(world_id)
        if slot is None or not slot.scene_stale:
            return True
        slot.scene_stale = False
        ok = await self.reload_scene(world_id)
        if not ok:
            log.warning("world %s: new units take effect at its next start", world_id)
        return ok

    def _sync_slots(self) -> None:
        for record in self.registry.list():
            if record.id not in self._slots:
                slot = _WorldSlot(record)
                slot.units = [str(u["id"]) for u in read_scene_units(self.registry.project_dir(record.id), record.scene)]
                self._slots[record.id] = slot
                self._publish_world(slot)
            else:
                self._slots[record.id].record = record

    def _slot(self, world_id: str) -> _WorldSlot:
        record = self.registry.require(world_id)
        slot = self._slots.get(world_id)
        if slot is None:
            slot = _WorldSlot(record)
            slot.units = [str(u["id"]) for u in read_scene_units(self.registry.project_dir(record.id), record.scene)]
            self._slots[world_id] = slot
        else:
            slot.record = record
        return slot

    def active_count(self) -> int:
        return sum(1 for s in self._slots.values() if s.state in ("STARTING", "RUNNING"))

    def status(self, world_id: str) -> WorldStatus:
        slot = self._slot(world_id)
        r = slot.record
        return WorldStatus(
            id=r.id,
            name=r.name,
            scene=r.scene,
            preset=r.preset,
            state=slot.state,
            clock_mode=r.clock_mode,
            fixed_hour=r.fixed_hour,
            max_active_residents=r.max_active_residents,
            enabled=r.lifecycle.enabled,
            autostart=r.lifecycle.autostart,
            created_at=r.created_at,
            tick=slot.tick,
            time_of_day=slot.time_of_day,
            weather=slot.weather,
            active_views=max(slot.active_views, slot.lease.viewer_count),
            units=list(slot.units),
            residents=list(slot.residents),
            session=slot.session,
            error=slot.error,
        )

    def list_statuses(self) -> list[WorldStatus]:
        self._sync_slots()
        return [self.status(rec.id) for rec in self.registry.list()]

    def running_target(self, world_id: str) -> RunningTarget | None:
        slot = self._slots.get(world_id)
        if slot is None or slot.state != "RUNNING" or slot.runner is None:
            return None
        return RunningTarget(
            world_id=world_id,
            port=slot.runner.port,
            view_token=slot.runner.view_token,
            lease=slot.lease,
        )

    def lease_for(self, world_id: str) -> InputLeaseManager:
        return self._slot(world_id).lease

    def start_autostart(self) -> None:
        """Kick off autostart worlds non-blockingly at host boot (SPEC §40.4)."""
        for record in self.registry.list():
            if not record.lifecycle.enabled or not record.lifecycle.autostart:
                continue
            if self.active_count() >= self.max_running_worlds:
                log.warning(
                    "skipping autostart for world %s: MAX_RUNNING_WORLDS=%d reached",
                    record.id, self.max_running_worlds,
                )
                break
            try:
                self.start_world(record.id)
            except Exception:
                log.warning("autostart failed for world %s", record.id, exc_info=True)

    def start_world(self, world_id: str) -> WorldStatus:
        """Non-blocking start: schedules supervision task and returns immediately (SPEC §40.4)."""
        slot = self._slot(world_id)
        if slot.state in ("STARTING", "RUNNING"):
            return self.status(world_id)
        if self.active_count() >= self.max_running_worlds:
            raise WorldCapacityError(
                f"MAX_RUNNING_WORLDS ({self.max_running_worlds}) reached; stop another world first"
            )
        slot.stop_requested = False
        slot.error = None
        slot.crash_times.clear()
        slot.state = "STARTING"
        self._publish_world(slot)
        slot.task = asyncio.create_task(self._supervise(slot), name=f"world-sup-{world_id}")
        return self.status(world_id)

    @staticmethod
    def _fail_scene_waiter(slot: _WorldSlot) -> None:
        waiter = slot.scene_waiter
        slot.scene_waiter = None
        if waiter is not None and not waiter.done():
            waiter.set_result(False)

    async def stop_world(self, world_id: str) -> WorldStatus:
        slot = self._slot(world_id)
        slot.stop_requested = True
        self._fail_scene_waiter(slot)
        runner = slot.runner
        task = slot.task
        if runner is not None:
            try:
                await runner.stop()
            except Exception:
                log.warning("world %s: runner stop failed", world_id, exc_info=True)
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
        self._fail_scene_waiter(slot)
        slot.runner = None
        slot.task = None
        slot.state = "STOPPED"
        slot.session = None
        slot.error = None
        self._publish_world(slot)
        return self.status(world_id)

    async def restart_world(self, world_id: str) -> WorldStatus:
        await self.stop_world(world_id)
        return self.start_world(world_id)

    async def remove_world(self, world_id: str) -> WorldRecord | None:
        if world_id in self._slots:
            await self.stop_world(world_id)
            self._slots.pop(world_id, None)
        removed = self.registry.delete(world_id)
        if removed is not None:
            # Its save goes with it (SPEC §40.5): a folder left in place was booted
            # by the next World given the same name, residents and all.
            await asyncio.to_thread(self._archive_world_dir, world_id)
            self.hub.publish("world_removed", {"world_id": world_id})
            self.hub.sticky.pop(("world", world_id), None)
        return removed

    def _archive_world_dir(self, world_id: str) -> None:
        src = self.registry.world_dir(world_id)
        if not src.exists():
            return
        stamp = datetime.fromtimestamp(self.clock.now()).strftime("%Y%m%d-%H%M%S")
        dest = self.registry.archive_dir(world_id, stamp)
        n = 2
        while dest.exists():
            dest = self.registry.archive_dir(world_id, f"{stamp}-{n}")
            n += 1
        dest.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.replace(src, dest)
        except OSError:
            log.warning("world %s: could not archive %s", world_id, src, exc_info=True)

    async def stop_all(self) -> None:
        for task in list(self._job_tasks):
            if not task.done():
                task.cancel()
        if self._job_tasks:
            await asyncio.gather(*self._job_tasks, return_exceptions=True)
        self._job_tasks.clear()
        await asyncio.gather(
            *(self.stop_world(wid) for wid in list(self._slots)),
            return_exceptions=True,
        )

    def create_world_from_preset(
        self,
        *,
        name: str,
        preset: str,
        world_id: str | None = None,
        clock_mode: str = "realtime",
        fixed_hour: float = 18.0,
        autostart: bool = False,
        max_active_residents: int = 8,
        floors: int | None = None,
        units_per_floor: int | None = None,
    ) -> WorldRecord:
        custom_layout = floors is not None or units_per_floor is not None
        if custom_layout and preset != "house-tower":
            raise ValueError("tower floors and units per floor apply only to the House Tower preset")
        taken = self.registry.taken_ids()
        if world_id and world_id in taken:
            # Checked before anything is written: scaffolding into a taken id
            # overwrote that World's project before the registry refused it.
            raise ValueError(f"world id already in use: {world_id}")
        wid = world_id or new_world_id(name, taken)
        world_dir = self.registry.world_dir(wid)
        fresh_dir = not world_dir.exists()
        project_dir = world_dir / "project"
        scene = scaffold_world_project(
            project_dir,
            world_id=wid,
            name=name,
            preset_id=preset,
            engine_dir=self.engine_dir,
            library_dir=self.library_dir,
        )
        if custom_layout:
            # Builder defaults (2 x 4) fill whichever half of the layout was left out.
            try:
                build_tower_layout(
                    project_dir,
                    scene_id=scene,
                    floors=2 if floors is None else int(floors),
                    units_per_floor=4 if units_per_floor is None else int(units_per_floor),
                    engine_dir=self.engine_dir,
                    node_bin=resolve_node_bin(self._configured_node_bin) or "",
                )
            except ValueError:
                if fresh_dir:
                    shutil.rmtree(world_dir, ignore_errors=True)
                raise
        (self.registry.world_dir(wid) / "saves").mkdir(parents=True, exist_ok=True)
        (self.registry.world_dir(wid) / "backups").mkdir(parents=True, exist_ok=True)
        record = WorldRecord(
            id=wid,
            name=name.strip(),
            project=project_dir.relative_to(self.registry.data_root).as_posix(),
            scene=scene,
            preset=preset,
            clock_mode=clock_mode,  # type: ignore[arg-type]
            fixed_hour=fixed_hour,
            max_active_residents=max_active_residents,
        )
        record.lifecycle.autostart = autostart
        self.registry.add(record)
        slot = self._slot(wid)
        self._publish_world(slot)
        return record

    async def apply_clock(self, world_id: str) -> bool:
        """Push a World's edited `clock_mode` / `fixed_hour` into it while it runs
        (SPEC §40.5). Returns False when it is not running; it reads the record at
        its next start anyway."""
        slot = self._slots.get(world_id)
        record = self.registry.get(world_id)
        if slot is None or record is None or slot.runner is None or slot.state != "RUNNING":
            return False
        set_clock = getattr(slot.runner, "set_clock", None)
        if not callable(set_clock):
            return False
        await set_clock(record.clock_mode, record.fixed_hour)
        return True

    async def reload_manifest(self, world_id: str) -> bool:
        """Ask a running world-host to reload its merged asset manifest (SPEC §40.10)."""
        slot = self._slots.get(world_id)
        if slot is None or slot.runner is None or slot.state != "RUNNING":
            return False
        await slot.runner.send({"type": "manifest.reload"})
        return True

    def submit_create_job(
        self,
        *,
        kind: str,
        name: str,
        preset: str = "new-york",
        lat: float | None = None,
        lon: float | None = None,
        radius: int | None = None,
        floors: int | None = None,
        units_per_floor: int | None = None,
        clock_mode: str = "realtime",
        fixed_hour: float = 18.0,
        autostart: bool = False,
        start_after: bool = False,
    ) -> WorldJob:
        """Start an async world creation job and stream progress on ``/api/worlds/events``."""
        in_flight = {j.world_id for j in self._jobs.values() if j.status in ("queued", "running")}
        if len(in_flight) >= 4:
            raise WorldCapacityError("too many world creation jobs already running")
        wid = new_world_id(name, self.registry.taken_ids() | in_flight)
        job_id = f"job-{secrets.token_hex(6)}"
        job = WorldJob(id=job_id, kind=kind, world_id=wid, status="queued", progress=0.0, detail="queued")
        self._jobs[job_id] = job
        self._publish_job(job)

        async def _run() -> None:
            self._update_job(job, status="running", progress=0.15, detail="preparing world project")
            try:
                if kind in ("city", "template"):
                    if preset not in PRESET_BY_ID:
                        raise ValueError(f"unknown preset: {preset}")
                    await asyncio.to_thread(
                        self.create_world_from_preset,
                        name=name,
                        preset=preset,
                        world_id=wid,
                        clock_mode=clock_mode,
                        fixed_hour=fixed_hour,
                        autostart=autostart,
                        floors=floors,
                        units_per_floor=units_per_floor,
                    )
                    self._update_job(job, status="running", progress=0.9, detail="registered world")
                elif kind == "real_place":
                    if lat is None or lon is None:
                        raise ValueError("lat and lon are required for real_place import")
                    await self._run_real_place_import(
                        job,
                        world_id=wid,
                        name=name,
                        lat=lat,
                        lon=lon,
                        radius=radius or 600,
                        clock_mode=clock_mode,
                        fixed_hour=fixed_hour,
                        autostart=autostart,
                    )
                else:
                    raise ValueError(f"unsupported world job kind: {kind}")

                if start_after:
                    try:
                        self.start_world(wid)
                    except WorldCapacityError as exc:
                        log.warning("world %s created but not auto-started: %s", wid, exc)
                self._update_job(job, status="done", progress=1.0, detail="ready")
            except asyncio.CancelledError:
                self._update_job(job, status="failed", progress=1.0, detail="failed",
                                 error="stopped before it finished")
                raise
            except Exception as exc:
                self._update_job(job, status="failed", progress=1.0, detail="failed", error=str(exc))

        task = asyncio.create_task(_run(), name=f"world-job-{job_id}")
        self._job_tasks.add(task)
        task.add_done_callback(self._job_tasks.discard)
        return job

    def get_job(self, job_id: str) -> WorldJob | None:
        return self._jobs.get(job_id)

    def list_jobs(self) -> list[WorldJob]:
        return list(self._jobs.values())

    async def _run_real_place_import(
        self,
        job: WorldJob,
        *,
        world_id: str,
        name: str,
        lat: float,
        lon: float,
        radius: int,
        clock_mode: str,
        fixed_hour: float,
        autostart: bool,
    ) -> None:
        node_bin = resolve_node_bin(self._configured_node_bin)
        if node_bin is None:
            raise RuntimeError("Node >=22.18 is required to import real-world map data")
        project_dir = self.registry.world_dir(world_id) / "project"
        project_dir.mkdir(parents=True, exist_ok=True)
        # import-map.ts requires lowercase letters, digits, and dashes for --id and --scene.
        map_id = re.sub(r"[^a-z0-9-]+", "-", world_id.lower()).strip("-") or "map"
        if not map_id[0].isalnum():
            map_id = f"m-{map_id}"
        # Seed minimal project.json referencing shared library before invoking yuri3d map.
        self._update_job(job, status="running", progress=0.25, detail=f"fetching map tiles ({lat:.4f}, {lon:.4f})")
        await asyncio.to_thread(
            scaffold_world_project,
            project_dir,
            world_id=world_id,
            name=name,
            preset_id="empty",
            engine_dir=self.engine_dir,
            library_dir=self.library_dir,
        )
        cli = self.engine_dir / "tools" / "yuri3d.ts"
        popen_kwargs: dict[str, Any] = {}
        if os.name == "posix":
            popen_kwargs["start_new_session"] = True
        proc = await asyncio.create_subprocess_exec(
            node_bin,
            str(cli),
            "map",
            str(project_dir),
            "--id", map_id,
            "--scene", map_id,
            "--name", name,
            "--lat", str(lat),
            "--lon", str(lon),
            "--radius", str(max(200, min(int(radius), 2000))),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=str(self.engine_dir),
            **popen_kwargs,
        )
        try:
            _, stderr = await asyncio.wait_for(proc.communicate(), timeout=300.0)
        except asyncio.TimeoutError as exc:
            await _end_process_group(proc)
            raise RuntimeError("map import timed out after 300s") from exc
        except asyncio.CancelledError:
            # The host is stopping. The importer runs in a session of its own, so
            # nothing else will ever end it: it went on fetching tiles and writing
            # into the World's folder after the house had shut.
            await _end_process_group(proc)
            raise
        if proc.returncode != 0:
            raise RuntimeError(
                f"map import failed (exit {proc.returncode}): "
                f"{stderr.decode('utf-8', errors='replace').strip()[:300]}"
            )
        # Point project.json entryScene at the newly generated map scene.
        proj_path = project_dir / "project.json"
        if proj_path.is_file():
            try:
                proj = json.loads(proj_path.read_text(encoding="utf-8"))
                if isinstance(proj, dict) and map_id in (proj.get("scenes") or {}):
                    proj["entryScene"] = map_id
                    proj_path.write_text(json.dumps(proj, indent=2) + "\n", encoding="utf-8")
            except (OSError, json.JSONDecodeError):
                pass
        record = WorldRecord(
            id=world_id,
            name=name.strip(),
            project=project_dir.relative_to(self.registry.data_root).as_posix(),
            scene=map_id,
            preset="real_place",
            clock_mode=clock_mode,  # type: ignore[arg-type]
            fixed_hour=fixed_hour,
        )
        record.lifecycle.autostart = autostart
        self.registry.add(record)
        self._publish_world(self._slot(world_id))

    def _make_runner(self, slot: _WorldSlot) -> WorldRunner:
        project_dir = self.registry.project_dir(slot.record.id)
        autosave_path = self.registry.autosave_path(slot.record.id)
        on_msg = lambda msg: self._on_engine_message(slot, msg)  # noqa: E731
        if self._runner_factory is not None:
            return self._runner_factory(slot.record, project_dir, autosave_path, on_msg)
        node_bin = resolve_node_bin(self._configured_node_bin)
        if node_bin is None:
            raise RuntimeError(
                "Node.js >=22.18 not found; run ./install.sh or set YURIOS_NODE_BIN"
            )
        return NodeWorldRunner(
            slot.record,
            project_dir=project_dir,
            autosave_path=autosave_path,
            engine_dir=self.engine_dir,
            library_dir=self.library_dir,
            node_bin=node_bin,
            clock=self.clock,
            on_message=on_msg,
        )

    async def _supervise(self, slot: _WorldSlot) -> None:
        attempt = 0
        while not slot.stop_requested:
            slot.state = "STARTING"
            self._publish_world(slot)
            runner: WorldRunner | None = None
            try:
                slot.scene_stale = False
                project_dir = self.registry.project_dir(slot.record.id)
                if await asyncio.to_thread(follow_preset, project_dir, preset_id=slot.record.preset, library_dir=self.library_dir):
                    log.info("world %s: took its preset's current scene", slot.record.id)
                    slot.units = [str(u["id"]) for u in read_scene_units(project_dir, slot.record.scene)]
                runner = self._make_runner(slot)
                slot.runner = runner
                welcome = await runner.start()
                if slot.stop_requested:
                    await runner.stop()
                    return
                slot.state = "RUNNING"
                slot.error = None
                if isinstance(welcome, dict):
                    self._apply_welcome(slot, welcome)
                attempt = 0
                self._publish_world(slot)
                exit_code = await runner.wait_exit()
                await runner.stop()
                if slot.stop_requested:
                    return
                reason = (getattr(runner, "exit_reason", None)
                          or f"world process exited unexpectedly (code {exit_code})")
            except asyncio.CancelledError:
                if runner is not None:
                    await runner.stop()
                raise
            except Exception as exc:
                reason = str(exc)
                if runner is not None:
                    try:
                        await runner.stop()
                    except Exception:
                        pass
            finally:
                self._fail_scene_waiter(slot)
                slot.runner = None
                slot.session = None

            if slot.stop_requested:
                return

            now = self.clock.now()
            slot.crash_times = [t for t in slot.crash_times if now - t <= self._crash_window_s]
            slot.crash_times.append(now)
            slot.error = reason
            log.warning("world %s crashed (%d/%d): %s", slot.record.id, len(slot.crash_times), self._max_rapid_crashes, reason)

            if len(slot.crash_times) >= self._max_rapid_crashes:
                slot.state = "CRASHED"
                self._publish_world(slot)
                return

            delay = self._backoff_steps[min(attempt, len(self._backoff_steps) - 1)]
            attempt += 1
            slot.state = "STARTING"
            self._publish_world(slot)
            await self.clock.sleep(delay)

    def _apply_welcome(self, slot: _WorldSlot, msg: dict[str, Any]) -> None:
        if isinstance(msg.get("session"), str):
            slot.session = msg["session"]
        if isinstance(msg.get("tick"), int):
            slot.tick = msg["tick"]
        if isinstance(msg.get("timeOfDay"), (int, float)):
            slot.time_of_day = float(msg["timeOfDay"])
        if isinstance(msg.get("weather"), str):
            slot.weather = msg["weather"]
        if isinstance(msg.get("units"), list):
            slot.units = [str(u) for u in msg["units"]]
        if isinstance(msg.get("residents"), list):
            slot.residents = [str(r) for r in msg["residents"]]

    def _on_engine_message(self, slot: _WorldSlot, msg: dict[str, Any]) -> None:
        msg_type = msg.get("type")
        if msg_type == "welcome":
            self._apply_welcome(slot, msg)
            self._publish_world(slot)
        elif msg_type == "user":
            if isinstance(msg.get("tick"), int):
                slot.tick = msg["tick"]
            if isinstance(msg.get("timeOfDay"), (int, float)):
                slot.time_of_day = float(msg["timeOfDay"])
            if isinstance(msg.get("weather"), str):
                slot.weather = msg["weather"]
            if isinstance(msg.get("active_views"), int):
                slot.active_views = msg["active_views"]
            self._publish_world(slot)
        elif msg_type == "lifecycle":
            self.hub.publish("world_lifecycle", {"world_id": slot.record.id, **msg})
            if msg.get("kind") == "scene_changed" and slot.scene_waiter is not None \
                    and not slot.scene_waiter.done():
                slot.scene_waiter.set_result(True)
        elif msg_type == "diagnostic" and msg.get("code") == "SCENE_RELOAD_FAILED":
            if slot.scene_waiter is not None and not slot.scene_waiter.done():
                slot.scene_waiter.set_result(False)
        for listener in list(self._message_listeners):
            try:
                listener(slot.record.id, msg)
            except Exception:
                log.warning("world %s message listener error", slot.record.id, exc_info=True)

    def _publish_world(self, slot: _WorldSlot) -> None:
        payload = self.status(slot.record.id).to_dict()
        self.hub.publish("world", {"world": payload}, sticky=("world", slot.record.id))
        if slot.state != slot.last_notified_state:
            slot.last_notified_state = slot.state
            for listener in list(self._state_listeners):
                try:
                    listener(slot.record.id, slot.state)
                except Exception:
                    log.warning("world %s state listener error", slot.record.id, exc_info=True)

    def _update_job(
        self,
        job: WorldJob,
        *,
        status: Any,
        progress: float,
        detail: str,
        error: str | None = None,
    ) -> None:
        job.status = status
        job.progress = progress
        job.detail = detail
        job.error = error
        job.updated_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        self._publish_job(job)

    def _publish_job(self, job: WorldJob) -> None:
        key = ("world_job", job.id)
        if job.status in ("done", "failed", "cancelled"):
            # Evict finished jobs from sticky replay so `/api/worlds/events` never
            # grows unbounded across many jobs (HIGH-15), while still fanning the
            # terminal status out to live subscribers.
            self.hub.clear_sticky(key)
            self.hub.publish("world_job", {"job": job.to_dict()})
            self._prune_finished_jobs()
        else:
            self.hub.publish("world_job", {"job": job.to_dict()}, sticky=key)

    def _prune_finished_jobs(self, limit: int = 64) -> None:
        terminal = [jid for jid, j in self._jobs.items()
                    if j.status in ("done", "failed", "cancelled")]
        for jid in terminal[:-limit]:
            self._jobs.pop(jid, None)
