"""``host-v1`` protocol contract validation and message builders (SPEC §40.4).

Mirrors ``engine/packages/schema/src/host.ts`` and is validated against the
shared fixture ``engine/packages/schema/fixtures/host-v1.json``.
"""
from __future__ import annotations

import math
import re
from collections.abc import Mapping
from typing import Any

HOST_PROTOCOL_VERSION = "host-v1"

_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
_CLOCK_MODES = frozenset({"realtime", "fixed", "sim"})
_INTENT_KINDS = frozenset({"moveTo", "approach", "interact", "sayTo", "goHome", "stop"})
_OUTCOME_STATUSES = frozenset({"done", "blocked", "unreachable", "cancelled", "timeout"})
_LIFECYCLE_KINDS = frozenset({
    "body_ready", "world_closing", "scene_changed", "displaced", "saved", "engaged", "disengaged",
})
_WEATHER_KINDS = frozenset({"clear", "cloudy", "overcast", "fog", "rain", "storm", "snow"})
_DRIVERS = frozenset({"external", "schedule"})


def _is_id(value: object) -> bool:
    return isinstance(value, str) and bool(_ID_RE.fullmatch(value))


def _is_num(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_vec3(value: object) -> bool:
    return (
        isinstance(value, list)
        and len(value) == 3
        and all(_is_num(v) and -1e6 <= float(v) <= 1e6 for v in value)
    )


def _check_keys(obj: Mapping[str, Any], required: set[str], optional: set[str]) -> str | None:
    keys = set(obj.keys())
    missing = required - keys
    if missing:
        return f"missing required field(s): {', '.join(sorted(missing))}"
    extra = keys - required - optional
    if extra:
        return f"unexpected field(s): {', '.join(sorted(extra))}"
    return None


def validate_host_to_engine(raw: object) -> tuple[bool, str | None]:
    """Validate one Host -> Engine ``host-v1`` message."""
    if not isinstance(raw, Mapping):
        return False, "message must be a JSON object"
    msg_type = raw.get("type")
    if not isinstance(msg_type, str):
        return False, "missing string 'type'"

    if msg_type == "hello":
        err = _check_keys(raw, {"type", "protocol", "worldId", "personaBound"}, set())
        if err:
            return False, err
        if raw["protocol"] != HOST_PROTOCOL_VERSION:
            return False, f"unsupported protocol {raw['protocol']!r}"
        if not _is_id(raw["worldId"]) or not isinstance(raw["personaBound"], bool):
            return False, "invalid hello payload"
        return True, None

    if msg_type == "clock.sync":
        err = _check_keys(raw, {"type", "mode", "epochMs", "hourOfDay"}, set())
        if err:
            return False, err
        if raw["mode"] not in _CLOCK_MODES:
            return False, f"invalid clock mode {raw['mode']!r}"
        if not _is_num(raw["epochMs"]) or float(raw["epochMs"]) < 0:
            return False, "epochMs must be >= 0"
        if not _is_num(raw["hourOfDay"]) or not (0.0 <= float(raw["hourOfDay"]) <= 24.0):
            return False, "hourOfDay must be in [0, 24]"
        return True, None

    if msg_type == "resident.add":
        err = _check_keys(
            raw,
            {"type", "actorId", "characterId", "name"},
            {"unitId", "vrmUrl", "metrics", "driver"},
        )
        if err:
            return False, err
        if not _is_id(raw["actorId"]) or not _is_id(raw["characterId"]):
            return False, "invalid actorId or characterId"
        if not isinstance(raw["name"], str) or not (1 <= len(raw["name"]) <= 120):
            return False, "invalid resident name"
        if "unitId" in raw and not _is_id(raw["unitId"]):
            return False, "invalid unitId"
        if "vrmUrl" in raw and (not isinstance(raw["vrmUrl"], str) or not (1 <= len(raw["vrmUrl"]) <= 512)):
            return False, "invalid vrmUrl"
        if "driver" in raw and raw["driver"] not in _DRIVERS:
            return False, "invalid driver"
        if "metrics" in raw:
            metrics = raw["metrics"]
            if not isinstance(metrics, Mapping):
                return False, "metrics must be an object"
            merr = _check_keys(metrics, set(), {"height", "eyeHeight", "radius"})
            if merr:
                return False, merr
            for field_name, ceiling in (("height", 5.0), ("eyeHeight", 5.0), ("radius", 2.0)):
                if field_name in metrics:
                    val = metrics[field_name]
                    if not _is_num(val) or not (0.0 < float(val) <= ceiling):
                        return False, f"invalid metrics.{field_name}"
        return True, None

    if msg_type == "resident.remove":
        err = _check_keys(raw, {"type", "actorId"}, set())
        if err:
            return False, err
        return (_is_id(raw["actorId"]), None if _is_id(raw["actorId"]) else "invalid actorId")

    if msg_type == "resident.driver":
        err = _check_keys(raw, {"type", "actorId", "driver"}, set())
        if err:
            return False, err
        if not _is_id(raw["actorId"]) or raw["driver"] not in _DRIVERS:
            return False, "invalid resident.driver payload"
        return True, None

    if msg_type == "presentation":
        err = _check_keys(raw, {"type", "actorId", "op"}, {"params"})
        if err:
            return False, err
        if not _is_id(raw["actorId"]) or not isinstance(raw["op"], str) or not (1 <= len(raw["op"]) <= 64):
            return False, "invalid presentation payload"
        if "params" in raw and not isinstance(raw["params"], Mapping):
            return False, "presentation.params must be an object"
        return True, None

    if msg_type == "intent":
        err = _check_keys(raw, {"type", "id", "actorId", "kind"}, {"target", "verb", "text"})
        if err:
            return False, err
        if not _is_id(raw["id"]) or not _is_id(raw["actorId"]) or raw["kind"] not in _INTENT_KINDS:
            return False, "invalid intent header"
        if "target" in raw:
            target = raw["target"]
            if not ((isinstance(target, str) and 1 <= len(target) <= 128) or _is_vec3(target)):
                return False, "invalid intent target"
        if "verb" in raw and (not isinstance(raw["verb"], str) or not (1 <= len(raw["verb"]) <= 64)):
            return False, "invalid intent verb"
        if "text" in raw and (not isinstance(raw["text"], str) or len(raw["text"]) > 2000):
            return False, "invalid intent text"
        return True, None

    if msg_type == "speech":
        err = _check_keys(raw, {"type", "actorId", "active"}, {"text", "target"})
        if err:
            return False, err
        if not _is_id(raw["actorId"]) or not isinstance(raw["active"], bool):
            return False, "invalid speech header"
        if "text" in raw and (not isinstance(raw["text"], str) or len(raw["text"]) > 4000):
            return False, "invalid speech text"
        if "target" in raw and not _is_id(raw["target"]):
            return False, "invalid speech target"
        return True, None

    if msg_type == "user.focus":
        err = _check_keys(raw, {"type", "actorId"}, set())
        if err:
            return False, err
        actor = raw["actorId"]
        if actor is not None and not _is_id(actor):
            return False, "invalid actorId"
        return True, None

    if msg_type == "user.arrive":
        err = _check_keys(raw, {"type"}, {"unitId", "actorId"})
        if err:
            return False, err
        if "unitId" in raw and not _is_id(raw["unitId"]):
            return False, "invalid unitId"
        if "actorId" in raw and not _is_id(raw["actorId"]):
            return False, "invalid actorId"
        return True, None

    if msg_type == "save.now":
        err = _check_keys(raw, {"type", "requestId"}, set())
        if err:
            return False, err
        return (_is_id(raw["requestId"]), None if _is_id(raw["requestId"]) else "invalid requestId")

    if msg_type in ("manifest.reload", "scene.reload"):
        err = _check_keys(raw, {"type"}, set())
        if err:
            return False, err
        return True, None

    return False, f"unknown host-v1 message type {msg_type!r}"


def validate_engine_to_host(raw: object) -> tuple[bool, str | None]:
    """Validate one Engine -> Host ``host-v1`` message."""
    if not isinstance(raw, Mapping):
        return False, "message must be a JSON object"
    msg_type = raw.get("type")
    if not isinstance(msg_type, str):
        return False, "missing string 'type'"

    if msg_type == "welcome":
        err = _check_keys(
            raw,
            {"type", "protocol", "session", "tick", "sceneId", "units", "residents"},
            {"timeOfDay", "weather"},
        )
        if err:
            return False, err
        if raw["protocol"] != HOST_PROTOCOL_VERSION:
            return False, f"unsupported protocol {raw['protocol']!r}"
        if not isinstance(raw["session"], str) or not raw["session"]:
            return False, "invalid session"
        if not _is_int(raw["tick"]) or raw["tick"] < 0 or not _is_id(raw["sceneId"]):
            return False, "invalid tick or sceneId"
        if not isinstance(raw["units"], list) or not all(_is_id(u) for u in raw["units"]):
            return False, "invalid units"
        if not isinstance(raw["residents"], list) or not all(_is_id(r) for r in raw["residents"]):
            return False, "invalid residents"
        if "timeOfDay" in raw and (not _is_num(raw["timeOfDay"]) or not (0.0 <= float(raw["timeOfDay"]) <= 24.0)):
            return False, "invalid timeOfDay"
        if "weather" in raw and raw["weather"] not in _WEATHER_KINDS:
            return False, "invalid weather"
        return True, None

    if msg_type == "perception":
        err = _check_keys(
            raw,
            {"type", "actorId", "tick", "location", "nearby_actors", "nearby_objects", "actions", "heard"},
            set(),
        )
        if err:
            return False, err
        if not _is_id(raw["actorId"]) or not _is_int(raw["tick"]) or raw["tick"] < 0:
            return False, "invalid perception header"
        if not isinstance(raw["location"], Mapping):
            return False, "location must be an object"
        lerr = _check_keys(raw["location"], set(), {"building", "floor", "unit", "room"})
        if lerr:
            return False, lerr
        if not isinstance(raw["nearby_actors"], list) or not isinstance(raw["nearby_objects"], list):
            return False, "nearby_actors and nearby_objects must be arrays"
        if not isinstance(raw["actions"], list) or not all(isinstance(a, str) for a in raw["actions"]):
            return False, "actions must be string array"
        if not isinstance(raw["heard"], list):
            return False, "heard must be array"
        return True, None

    if msg_type == "outcome":
        err = _check_keys(raw, {"type", "intent_id", "actorId", "status"}, {"reason"})
        if err:
            return False, err
        if not _is_id(raw["intent_id"]) or not _is_id(raw["actorId"]) or raw["status"] not in _OUTCOME_STATUSES:
            return False, "invalid outcome"
        if "reason" in raw and (not isinstance(raw["reason"], str) or len(raw["reason"]) > 500):
            return False, "invalid outcome reason"
        return True, None

    if msg_type == "user":
        err = _check_keys(
            raw,
            {"type", "position", "near", "freecam", "active_views"},
            {"unit", "tick", "timeOfDay", "weather"},
        )
        if err:
            return False, err
        if not _is_vec3(raw["position"]):
            return False, "position must be a 3-element numeric vector"
        if not isinstance(raw["near"], list) or not all(_is_id(a) for a in raw["near"]):
            return False, "near must be array of ids"
        if not isinstance(raw["freecam"], bool) or not _is_int(raw["active_views"]) or raw["active_views"] < 0:
            return False, "invalid freecam or active_views"
        if "unit" in raw and raw["unit"] is not None and not _is_id(raw["unit"]):
            return False, "invalid unit"
        if "tick" in raw and (not _is_int(raw["tick"]) or raw["tick"] < 0):
            return False, "invalid tick"
        if "timeOfDay" in raw and (not _is_num(raw["timeOfDay"]) or not (0.0 <= float(raw["timeOfDay"]) <= 24.0)):
            return False, "invalid timeOfDay"
        if "weather" in raw and raw["weather"] not in _WEATHER_KINDS:
            return False, "invalid weather"
        return True, None

    if msg_type == "lifecycle":
        err = _check_keys(raw, {"type", "kind"}, {"actorId", "requestId", "detail"})
        if err:
            return False, err
        if raw["kind"] not in _LIFECYCLE_KINDS:
            return False, "invalid lifecycle kind"
        if "actorId" in raw and not _is_id(raw["actorId"]):
            return False, "invalid actorId"
        if "requestId" in raw and not _is_id(raw["requestId"]):
            return False, "invalid requestId"
        if "detail" in raw and (not isinstance(raw["detail"], str) or len(raw["detail"]) > 500):
            return False, "invalid detail"
        return True, None

    if msg_type == "diagnostic":
        err = _check_keys(raw, {"type", "code", "message"}, {"rawType"})
        if err:
            return False, err
        if not isinstance(raw["code"], str) or not (1 <= len(raw["code"]) <= 64):
            return False, "invalid diagnostic code"
        if not isinstance(raw["message"], str) or not (1 <= len(raw["message"]) <= 500):
            return False, "invalid diagnostic message"
        if "rawType" in raw and (not isinstance(raw["rawType"], str) or len(raw["rawType"]) > 64):
            return False, "invalid diagnostic rawType"
        return True, None

    return False, f"unknown engine->host message type {msg_type!r}"


def make_hello(world_id: str, *, persona_bound: bool = True) -> dict[str, Any]:
    return {
        "type": "hello",
        "protocol": HOST_PROTOCOL_VERSION,
        "worldId": world_id,
        "personaBound": persona_bound,
    }


def make_clock_sync(mode: str, epoch_ms: float, hour_of_day: float) -> dict[str, Any]:
    return {
        "type": "clock.sync",
        "mode": mode,
        "epochMs": max(0.0, float(epoch_ms)),
        "hourOfDay": float(hour_of_day) % 24.0,
    }


def make_save_now(request_id: str) -> dict[str, Any]:
    return {"type": "save.now", "requestId": request_id}


def make_user_focus(actor_id: str | None) -> dict[str, Any]:
    return {"type": "user.focus", "actorId": actor_id}


def make_user_arrive(*, unit_id: str | None = None, actor_id: str | None = None) -> dict[str, Any]:
    msg: dict[str, Any] = {"type": "user.arrive"}
    if unit_id is not None:
        msg["unitId"] = unit_id
    if actor_id is not None:
        msg["actorId"] = actor_id
    return msg


def make_resident_add(
    *,
    actor_id: str,
    character_id: str,
    name: str,
    unit_id: str | None = None,
    vrm_url: str | None = None,
    metrics: dict[str, float] | None = None,
    driver: str = "external",
) -> dict[str, Any]:
    msg: dict[str, Any] = {
        "type": "resident.add",
        "actorId": actor_id,
        "characterId": character_id,
        "name": name[:120] or actor_id,
        "driver": driver,
    }
    if unit_id:
        msg["unitId"] = unit_id
    if vrm_url:
        msg["vrmUrl"] = vrm_url
    if metrics:
        clean = {k: float(v) for k, v in metrics.items() if k in ("height", "eyeHeight", "radius") and v is not None and float(v) > 0}
        if clean:
            msg["metrics"] = clean
    return msg


def make_resident_remove(actor_id: str) -> dict[str, Any]:
    return {"type": "resident.remove", "actorId": actor_id}


def make_resident_driver(actor_id: str, driver: str) -> dict[str, Any]:
    return {"type": "resident.driver", "actorId": actor_id, "driver": driver}


def make_intent(
    *,
    intent_id: str,
    actor_id: str,
    kind: str,
    target: str | list[float] | None = None,
    verb: str | None = None,
    text: str | None = None,
) -> dict[str, Any]:
    msg: dict[str, Any] = {
        "type": "intent",
        "id": intent_id,
        "actorId": actor_id,
        "kind": kind,
    }
    if target is not None:
        msg["target"] = target
    if verb:
        msg["verb"] = verb
    if text is not None:
        msg["text"] = text
    return msg


def make_presentation(actor_id: str, op: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    msg: dict[str, Any] = {"type": "presentation", "actorId": actor_id, "op": op}
    if params:
        msg["params"] = dict(params)
    return msg


def make_speech(
    actor_id: str,
    *,
    active: bool = True,
    text: str | None = None,
    target: str | None = None,
) -> dict[str, Any]:
    """Build a ``host-v1`` ``speech`` notification for engine earshot routing (SPEC §40.9)."""
    msg: dict[str, Any] = {"type": "speech", "actorId": actor_id, "active": bool(active)}
    if text is not None:
        msg["text"] = text[:4000]
    if target:
        msg["target"] = target
    return msg
