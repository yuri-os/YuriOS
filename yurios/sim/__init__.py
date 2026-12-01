"""Simulated 3D Worlds service: registry, Node supervision, host-v1 connector, and proxy (SPEC §40)."""
from __future__ import annotations

from .connector import HostConnector
from .fake import FakeWorld
from .models import (
    CLOCK_MODES,
    ClockMode,
    WorldBudget,
    WorldJob,
    WorldLifecycle,
    WorldRecord,
    WorldState,
    WorldStatus,
    new_world_id,
    validate_world_id,
)
from .protocol import (
    HOST_PROTOCOL_VERSION,
    make_clock_sync,
    make_hello,
    make_save_now,
    make_user_arrive,
    make_user_focus,
    validate_engine_to_host,
    validate_host_to_engine,
)
from .proxy import (
    MAX_CLIENT_VIEW_FRAME_BYTES,
    CoalescingViewQueue,
    InputLeaseManager,
    is_lease_gated,
)
from .registry import (
    PRESET_BY_ID,
    WORLD_PRESETS,
    WORLDS_SCHEMA_VERSION,
    WorldPreset,
    WorldRegistry,
    scaffold_world_project,
)
from .supervisor import (
    NodeWorldRunner,
    RunningTarget,
    WorldCapacityError,
    WorldRunner,
    WorldSupervisor,
    resolve_node_bin,
)

__all__ = [
    "CLOCK_MODES",
    "ClockMode",
    "CoalescingViewQueue",
    "FakeWorld",
    "HOST_PROTOCOL_VERSION",
    "HostConnector",
    "InputLeaseManager",
    "MAX_CLIENT_VIEW_FRAME_BYTES",
    "NodeWorldRunner",
    "PRESET_BY_ID",
    "RunningTarget",
    "WORLDS_SCHEMA_VERSION",
    "WORLD_PRESETS",
    "WorldBudget",
    "WorldCapacityError",
    "WorldJob",
    "WorldLifecycle",
    "WorldPreset",
    "WorldRecord",
    "WorldRegistry",
    "WorldRunner",
    "WorldState",
    "WorldStatus",
    "WorldSupervisor",
    "is_lease_gated",
    "make_clock_sync",
    "make_hello",
    "make_save_now",
    "make_user_arrive",
    "make_user_focus",
    "new_world_id",
    "resolve_node_bin",
    "scaffold_world_project",
    "validate_engine_to_host",
    "validate_host_to_engine",
    "validate_world_id",
]
