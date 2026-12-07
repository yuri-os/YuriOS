"""Cross-language contract test for ``host-v1`` (SPEC §40.4, §40.13)."""
from __future__ import annotations

import json
from pathlib import Path

from yurios.sim.protocol import (
    HOST_PROTOCOL_VERSION,
    make_clock_sync,
    make_hello,
    make_save_now,
    make_user_arrive,
    make_user_focus,
    validate_engine_to_host,
    validate_host_to_engine,
)

FIXTURE = Path(__file__).resolve().parents[1] / "engine" / "packages" / "schema" / "fixtures" / "host-v1.json"


def test_shared_host_v1_contract_fixtures():
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    assert data["protocol"] == HOST_PROTOCOL_VERSION

    for msg in data["hostToEngine"]["valid"]:
        ok, err = validate_host_to_engine(msg)
        assert ok, f"expected valid host->engine {msg}: {err}"

    for msg in data["hostToEngine"]["invalid"]:
        ok, _ = validate_host_to_engine(msg)
        assert not ok, f"expected invalid host->engine {msg}"

    for msg in data["engineToHost"]["valid"]:
        ok, err = validate_engine_to_host(msg)
        assert ok, f"expected valid engine->host {msg}: {err}"

    for msg in data["engineToHost"]["invalid"]:
        ok, _ = validate_engine_to_host(msg)
        assert not ok, f"expected invalid engine->host {msg}"


def test_message_builders_produce_valid_host_v1():
    for msg in (
        make_hello("new-york", persona_bound=True),
        make_clock_sync("realtime", 1_735_689_600_000.0, 18.5),
        make_save_now("save-1"),
        make_user_focus("resident.yuri"),
        make_user_focus(None),
        make_user_arrive(unit_id="unit_1a"),
    ):
        ok, err = validate_host_to_engine(msg)
        assert ok, f"{msg} rejected: {err}"
