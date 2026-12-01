"""Typed data models for simulated Worlds (SPEC §40.1, §40.5)."""
from __future__ import annotations

import re
import unicodedata
from collections.abc import Collection, Mapping
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any, Literal

WorldState = Literal["STOPPED", "STARTING", "RUNNING", "CRASHED"]
ClockMode = Literal["realtime", "fixed", "sim"]

CLOCK_MODES: tuple[ClockMode, ...] = ("realtime", "fixed", "sim")
_WORLD_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")


def validate_world_id(value: str) -> None:
    if not isinstance(value, str) or not _WORLD_ID_RE.fullmatch(value):
        raise ValueError(
            "world id must be 1-64 lowercase ASCII letters, digits, '.', '_' or '-'"
        )


def new_world_id(name: str, unavailable: Collection[str] = ()) -> str:
    """Return a URL-safe slug ID, appending ``-vN`` on collision."""
    ascii_name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    base = re.sub(r"[^a-z0-9]+", "-", ascii_name.lower()).strip("-")[:64] or "world"
    used = set(unavailable)
    if base not in used:
        return base
    version = 2
    while True:
        suffix = f"-v{version}"
        candidate = f"{base[:64 - len(suffix)].rstrip('-')}{suffix}"
        if candidate not in used:
            return candidate
        version += 1


@dataclass(slots=True)
class WorldLifecycle:
    enabled: bool = True
    autostart: bool = False


@dataclass(slots=True)
class WorldBudget:
    max_daily_usd: float = 0.0
    max_unattended_turns_per_hour: int = 30


@dataclass(slots=True)
class WorldRecord:
    """Persisted record for one world project in ``DATA_DIR/worlds.json`` (SPEC §40.5)."""
    id: str
    name: str
    project: str
    scene: str
    preset: str = ""
    clock_mode: ClockMode = "realtime"
    fixed_hour: float = 18.0
    lifecycle: WorldLifecycle = field(default_factory=WorldLifecycle)
    max_active_residents: int = 8
    budget: WorldBudget = field(default_factory=WorldBudget)
    created_at: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat(timespec="seconds")
    )

    def __post_init__(self) -> None:
        validate_world_id(self.id)
        if not isinstance(self.name, str) or not self.name.strip():
            raise ValueError("world name must not be empty")
        if self.clock_mode not in CLOCK_MODES:
            raise ValueError(f"unsupported clock_mode: {self.clock_mode}")
        if self.max_active_residents < 1 or self.max_active_residents > 64:
            raise ValueError("max_active_residents must be between 1 and 64")
        self.fixed_hour = float(self.fixed_hour) % 24.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> "WorldRecord":
        try:
            lifecycle_raw = raw.get("lifecycle", {})
            budget_raw = raw.get("budget", {})
            if not isinstance(lifecycle_raw, Mapping) or not isinstance(budget_raw, Mapping):
                raise ValueError("lifecycle and budget must be objects")
            clock_mode_raw = str(raw.get("clock_mode", "realtime"))
            if clock_mode_raw not in CLOCK_MODES:
                raise ValueError(f"unsupported clock_mode: {clock_mode_raw}")
            clock_mode: ClockMode = clock_mode_raw
            return cls(
                id=str(raw["id"]),
                name=str(raw["name"]),
                project=str(raw["project"]),
                scene=str(raw["scene"]),
                preset=str(raw.get("preset", "")),
                clock_mode=clock_mode,
                fixed_hour=float(raw.get("fixed_hour", 18.0)),
                lifecycle=WorldLifecycle(
                    enabled=bool(lifecycle_raw.get("enabled", True)),
                    autostart=bool(lifecycle_raw.get("autostart", False)),
                ),
                max_active_residents=int(raw.get("max_active_residents", 8)),
                budget=WorldBudget(
                    max_daily_usd=float(budget_raw.get("max_daily_usd", 0.0)),
                    max_unattended_turns_per_hour=int(
                        budget_raw.get("max_unattended_turns_per_hour", 30)
                    ),
                ),
                created_at=str(raw.get("created_at", "")),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"invalid world record: {exc}") from exc


@dataclass(slots=True)
class WorldStatus:
    """Live runtime status of a World, published over ``/api/worlds/events`` (SPEC §40.4)."""
    id: str
    name: str
    scene: str
    preset: str
    state: WorldState
    clock_mode: ClockMode
    fixed_hour: float
    max_active_residents: int
    enabled: bool
    autostart: bool
    created_at: str
    tick: int = 0
    time_of_day: float | None = None
    weather: str | None = None
    active_views: int = 0
    units: list[str] = field(default_factory=list)
    residents: list[str] = field(default_factory=list)
    session: str | None = None
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class WorldJob:
    """Async world creation / map-import job streamed on ``/api/worlds/events`` (SPEC §40.6)."""
    id: str
    kind: str
    world_id: str
    status: Literal["queued", "running", "done", "failed"] = "queued"
    progress: float = 0.0
    detail: str = ""
    error: str | None = None
    created_at: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat(timespec="seconds")
    )
    updated_at: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat(timespec="seconds")
    )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
