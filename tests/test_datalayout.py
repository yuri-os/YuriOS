"""The installation's data layout and its ordered, resumable steps (SPEC §45.8)."""
from __future__ import annotations

import json
import logging

import pytest

from yurios import datalayout
from yurios.datalayout import Step


def steps_writing(calls: list[str], *, fail_at: int | None = None):
    def run_for(number: int):
        def run(root):
            calls.append(f"step {number}")
            if number == fail_at:
                raise KeyboardInterrupt("the power went")
            (root / f"step-{number}").write_text("done")     # idempotent: a rewrite
        return run
    return tuple(Step(n, f"step {n}", run_for(n)) for n in (2, 3))


def test_an_installation_with_no_record_is_in_layout_one(tmp_path):
    assert datalayout.read(tmp_path)["layout"] == 1
    assert datalayout.pending(tmp_path) == []
    assert datalayout.upgrade(tmp_path) == []
    assert not (tmp_path / datalayout.RECORD).exists()       # nothing to say, nothing written


def test_pending_steps_run_in_order_and_are_recorded(tmp_path):
    calls: list[str] = []
    done = datalayout.upgrade(tmp_path, steps=steps_writing(calls), layout=3, version="0.4.0")
    assert done == ["step 2", "step 3"] and calls == ["step 2", "step 3"]
    record = datalayout.read(tmp_path)
    assert record["layout"] == 3 and record["written_by"] == "0.4.0"
    assert [a["layout"] for a in record["applied"]] == [2, 3] and "in_progress" not in record
    assert datalayout.upgrade(tmp_path, steps=steps_writing(calls), layout=3) == []
    assert calls == ["step 2", "step 3"]                      # never twice


def test_a_step_cut_off_is_run_again_from_the_start(tmp_path):
    calls: list[str] = []
    with pytest.raises(KeyboardInterrupt):
        datalayout.upgrade(tmp_path, steps=steps_writing(calls, fail_at=3), layout=3)
    record = datalayout.read(tmp_path)
    assert record["layout"] == 2 and record["in_progress"] == 3   # 2 done, 3 not claimed
    said: list[str] = []
    datalayout.upgrade(tmp_path, steps=steps_writing(calls), layout=3, log=said.append)
    assert calls == ["step 2", "step 3", "step 3"]
    assert any("resuming" in line for line in said)
    assert datalayout.read(tmp_path)["layout"] == 3


def test_newer_data_is_refused_with_the_way_back(tmp_path):
    (tmp_path / ".yurios").mkdir()
    (tmp_path / datalayout.RECORD).write_text(json.dumps({"layout": 5, "written_by": "0.9.0"}))
    with pytest.raises(datalayout.TooNew) as refused:
        datalayout.pending(tmp_path, steps=(), layout=1)
    assert "YuriOS 0.9.0" in str(refused.value) and "update rollback" in str(refused.value)


def test_a_server_refusing_newer_data_exits_so_it_is_not_restarted(tmp_path, capsys):
    (tmp_path / ".yurios").mkdir()
    (tmp_path / datalayout.RECORD).write_text(json.dumps({"layout": 99}))
    with pytest.raises(SystemExit) as stopped:
        datalayout.ensure_or_exit(tmp_path, log=logging.getLogger("test"))
    assert stopped.value.code == datalayout.REFUSE_EXIT
    assert "data layout 99" in capsys.readouterr().err


def test_an_unreadable_record_is_not_taken_for_layout_one(tmp_path):
    (tmp_path / ".yurios").mkdir()
    (tmp_path / datalayout.RECORD).write_text("{not json")
    with pytest.raises(ValueError):
        datalayout.read(tmp_path)


def test_the_shipped_steps_lead_to_the_shipped_layout():
    datalayout.check_steps(datalayout.STEPS, datalayout.LAYOUT)
    with pytest.raises(AssertionError):
        datalayout.check_steps((Step(3, "skips 2", lambda root: None),), 3)
