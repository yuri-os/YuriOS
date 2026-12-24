"""The timer board (SPEC §7.5) — host-side scheduling, in sim time (§13)."""
from __future__ import annotations

import datetime

import pytest

from yurios.world.tools.timers import how_often, next_due


def test_timer_lands_on_the_due_queue_when_the_clock_passes_it(clock, timers):
    timers.add(id="t1", label="tea", seconds=600)
    assert timers.poll() == []                 # not yet
    assert [t.id for t in timers.pending()] == ["t1"]

    clock.advance(599)
    assert timers.poll() == []
    clock.advance(1)
    landed = timers.poll()
    assert [t.id for t in landed] == ["t1"]
    assert timers.due.get_nowait().label == "tea"
    assert timers.pending() == []


def test_multiple_timers_land_in_due_order(clock, timers):
    timers.add(id="b", label="oven", seconds=120)
    timers.add(id="a", label="tea", seconds=60)
    clock.advance(200)
    timers.poll()
    assert timers.due.get_nowait().id == "a"   # nearer deadline announces first
    assert timers.due.get_nowait().id == "b"


def test_snapshot_is_the_public_due_ordered_shape(clock, timers):
    timers.add(id="later", label="the roast", seconds=120)
    timers.add(id="sooner", label="tea", seconds=60)

    assert timers.snapshot() == {"timers": [
        {"id": "sooner", "label": "tea", "due": clock.now() + 60},
        {"id": "later", "label": "the roast", "due": clock.now() + 120},
    ]}


def test_change_hook_fires_only_when_the_board_changes(clock, timers):
    snapshots = []
    timers.on_change = lambda: snapshots.append(timers.snapshot())

    timers.poll()
    timers.add(id="t1", label="tea", seconds=60)
    timers.poll()
    clock.advance(60)
    timers.poll()

    assert snapshots == [
        {"timers": [{"id": "t1", "label": "tea", "due": clock.now()}]},
        {"timers": []},
    ]


async def test_run_loop_polls_on_the_virtual_clock(clock, timers):
    """One pass of the production loop moves an elapsed timer without a real
    sleep — the VirtualClock advances instead of waiting."""
    import asyncio
    timers.add(id="t", label="tea", seconds=30)
    task = asyncio.create_task(timers.run())
    for _ in range(5):                          # a few loop iterations
        await asyncio.sleep(0)
    task.cancel()
    # the loop's clock.sleep calls advanced virtual time past the deadline
    assert clock.now() >= 1_000_030
    assert not timers.due.empty()


# ---- a promise outlives the process (§7.5) -----------------------------------
#
# The board used to be a list and nothing else, so every pending timer died with
# the server. At a ceiling of three hours that was a small loss; at a day
# (TIMER_MAX_MINUTES) "wake me at seven" set at midnight has a whole night to be
# restarted through, so the board is written to `<vault>/state/timers.json` and
# read back. A restored timer needs no catch-up logic: `due` is a wall epoch, so
# one that came due while she was down is simply already due.

from yurios.kernel.clock import VirtualClock                      # noqa: E402
from yurios.world.tools.timers import STALE_AFTER_S, TimerBoard   # noqa: E402


def board(vault, clock):
    return TimerBoard(clock, vault=vault)


def test_a_pending_timer_survives_the_process(tmp_path, clock):
    board(tmp_path, clock).add(id="t1", label="the roast", seconds=3600)

    restarted = board(tmp_path, VirtualClock(start=clock.now()))
    assert [(t.id, t.label) for t in restarted.pending()] == [("t1", "the roast")]


def test_a_timer_that_came_due_while_she_was_down_still_lands(tmp_path, clock):
    """The whole point. Nothing catches up: the due time simply passed."""
    board(tmp_path, clock).add(id="t1", label="wake him", seconds=7 * 3600)

    later = VirtualClock(start=clock.now() + 8 * 3600)       # restarted an hour late
    restarted = board(tmp_path, later)
    assert [t.id for t in restarted.poll()] == ["t1"]
    assert restarted.pending() == []


def test_a_landed_timer_stays_on_the_file_until_it_is_delivered(tmp_path, clock):
    """Landing is not keeping. Between `poll` and the announcement the promise
    lives only in memory — the queue, the bus, the mind's announce list — and a
    restart anywhere in there used to keep it zero times (§7.5)."""
    first = board(tmp_path, clock)
    first.add(id="t1", label="tea", seconds=60)
    clock.advance(61)
    assert [t.id for t in first.poll()] == ["t1"]
    assert first.pending() == [] and first.snapshot() == {"timers": []}
    assert first.poll() == [], "landed once is on the queue once"

    restarted = board(tmp_path, VirtualClock(start=clock.now()))
    assert [t.id for t in restarted.poll()] == ["t1"], "the restart owes it still"


def test_a_delivered_timer_is_not_restored_and_announced_twice(tmp_path, clock):
    """Off the file once delivered — a promise kept twice reads as her losing
    track, not as diligence."""
    first = board(tmp_path, clock)
    first.add(id="t1", label="tea", seconds=60)
    clock.advance(61)
    first.poll()
    assert first.ack("t1")

    restarted = board(tmp_path, VirtualClock(start=clock.now()))
    assert restarted.pending() == [] and restarted.poll() == []


def test_ack_takes_only_the_countdown_it_names(tmp_path, clock):
    """Two timers can share the default id; `due` tells them apart, and a timer
    still counting down is never acked."""
    b = board(tmp_path, clock)
    b.add(id="t", label="tea", seconds=60)
    b.add(id="t", label="oven", seconds=120)
    clock.advance(61)
    tea = b.poll()[0]
    assert not b.ack("t", clock.now() + 1000)
    assert b.ack("t", tea.due)
    assert not b.ack("t"), "the oven has not landed"
    assert [t.label for t in board(tmp_path, clock).pending()] == ["oven"]


def test_a_timer_older_than_the_longest_one_settable_is_dropped(tmp_path, clock):
    """A fortnight of countdowns announced at boot is noise, not delivery."""
    board(tmp_path, clock).add(id="t1", label="ancient", seconds=60)

    stale = VirtualClock(start=clock.now() + STALE_AFTER_S + 120)
    assert board(tmp_path, stale).pending() == []
    # …but one inside the window is still owed
    fresh = VirtualClock(start=clock.now() + STALE_AFTER_S - 120)
    assert [t.id for t in board(tmp_path, fresh).pending()] == ["t1"]


def test_the_board_is_untracked(tmp_path, clock):
    """It changes on every countdown, and what she *said* when one finished is
    already in the journal (world/inbox.py's reasoning, same file)."""
    b = board(tmp_path, clock)
    b.add(id="t1", label="tea", seconds=60)
    assert "timers.json" in (tmp_path / "state" / ".gitignore").read_text()


def test_it_shares_the_ignore_file_with_the_inbox(tmp_path, clock):
    """Both write into `state/.gitignore`; the second must append, not clobber."""
    from yurios.world.inbox import Inbox
    Inbox(tmp_path).add({"id": "i1", "ts": "2026-08-21T04:00:00", "text": "hey"})
    board(tmp_path, clock).add(id="t1", label="tea", seconds=60)
    ignored = (tmp_path / "state" / ".gitignore").read_text()
    assert "inbox.json" in ignored and "timers.json" in ignored


def test_an_unreadable_board_is_an_empty_one(tmp_path, clock):
    """Refusing to start her because a scheduling file was hand-edited would be
    the worse bug."""
    (tmp_path / "state").mkdir(parents=True)
    (tmp_path / "state" / "timers.json").write_text("{not json at all", encoding="utf-8")
    b = board(tmp_path, clock)
    assert b.pending() == []
    b.add(id="t1", label="tea", seconds=60)                  # …and the next add repairs it
    assert [t.id for t in board(tmp_path, clock).pending()] == ["t1"]


def test_non_finite_due_times_are_ignored(tmp_path, clock):
    (tmp_path / "state").mkdir(parents=True)
    (tmp_path / "state" / "timers.json").write_text(
        '{"timers":[{"id":"bad","label":"bad","due":NaN}]}',
        encoding="utf-8")
    assert board(tmp_path, clock).snapshot() == {"timers": []}


def test_no_vault_is_a_working_in_memory_board(clock):
    """The bare-runtime tests and a config with no Vault, exactly as before."""
    b = TimerBoard(clock)
    b.add(id="t1", label="tea", seconds=60)
    assert [t.id for t in b.pending()] == ["t1"] and b.path is None


# ---- a promise can be taken back (§7.5) --------------------------------------

from yurios.world.tools.timers import abandon_timer_goals          # noqa: E402


def test_cancel_takes_a_running_timer_off_the_board_and_the_file(tmp_path, clock):
    board = TimerBoard(clock, vault=tmp_path)
    snapshots = []
    board.on_change = lambda: snapshots.append(board.snapshot())
    board.add(id="tea", label="tea", seconds=600)
    board.add(id="oven", label="the oven", seconds=900)

    cancelled = board.cancel("tea")

    assert cancelled is not None and cancelled.label == "tea"
    assert [t.id for t in board.pending()] == ["oven"]
    assert snapshots[-1] == {"timers": [{"id": "oven", "label": "the oven",
                                         "due": clock.now() + 900}]}
    assert [t.id for t in TimerBoard(clock, vault=tmp_path).pending()] == ["oven"]
    assert board.was_cancelled("tea") and not board.was_cancelled("oven")
    clock.advance(600)
    assert board.poll() == [], "a cancelled timer never goes off"


def test_a_timer_that_already_went_off_is_past_cancelling(clock, timers):
    timers.add(id="tea", label="tea", seconds=60)
    clock.advance(60)
    timers.poll()
    assert timers.cancel("tea") is None
    assert timers.cancel("nope") is None
    assert not timers.due.empty(), "its announcement is still on its way"


def test_match_resolves_an_id_a_label_or_the_only_one(clock, timers):
    timers.add(id="a1", label="Tea", seconds=60)
    assert [t.id for t in timers.match("")] == ["a1"]      # "cancel it", one running
    timers.add(id="b2", label="the green tea", seconds=120)
    timers.add(id="c3", label="the oven", seconds=180)

    assert [t.id for t in timers.match("c3")] == ["c3"]
    assert [t.id for t in timers.match(" tea ")] == ["a1"], "a whole label wins"
    assert [t.id for t in timers.match("“oven”")] == ["c3"]
    assert [t.id for t in timers.match("green")] == ["b2"]
    assert len(timers.match("the")) == 2                    # ambiguous, never a guess
    assert len(timers.match("")) == 3
    assert timers.match("bath") == []


def test_cancelling_a_timer_lets_go_of_the_promise_it_owned(tmp_path, clock):
    from yurios.mind.goals import GoalStore
    from yurios.mind.vaultio import MindVault
    goals = GoalStore(MindVault(tmp_path / "vault"), clock)
    owned = goals.add("say hi when the timer fires", kind="reach_out",
                      meta={"timer_id": "t-hi"})
    other = goals.add("finish the reading list")

    closed = abandon_timer_goals(goals, "t-hi")

    assert [g.id for g in closed] == [owned.id]
    assert goals.get(owned.id).state == "abandoned"
    assert goals.get(owned.id).meta["completed_by"] == "timer_cancelled"
    assert goals.get(other.id).state == "pending"
    assert abandon_timer_goals(None, "t-hi") == []


# ---- the ones that repeat (SPEC §7.5) ----------------------------------------

def test_a_repeat_goes_back_on_the_board_as_it_lands(tmp_path, clock):
    timers = board(tmp_path, clock)
    first = timers.add(id="pills", label="pills", seconds=60, every="days:0123456")
    clock.advance(61)
    [landed] = timers.poll()
    [again] = timers.pending()
    assert (again.id, again.due) == ("pills", first.due + 86400)
    # a restart before it was said: said once, and still one run
    restarted = board(tmp_path, clock)
    assert [t.due for t in restarted.poll()] == [landed.due]
    assert [t.due for t in restarted.pending()] == [again.due]
    assert restarted.ack("pills", landed.due) and len(restarted.pending()) == 1


def test_days_away_owe_one_reminder_and_never_end_the_run(tmp_path, clock):
    timers = board(tmp_path, clock)
    due = timers.add(id="pills", label="pills", seconds=60, every="days:0123456").due
    clock.advance(5 * 86400)
    back = board(tmp_path, clock)
    assert back.poll() == [] and [t.due for t in back.pending()] == [due + 5 * 86400]


@pytest.mark.parametrize("every, hours, said", [
    ("days:0123456", 24, "every day"), ("days:01234", 24, "every weekday"),
    ("every:7200", 2, "every 2 hours"), ("every:172800", 48, "every 2 days"),
    ("every:0", None, "every week"), ("nonsense", None, "")])
def test_when_a_repeat_comes_round(every, hours, said):
    monday = datetime.datetime(2026, 7, 6, 9, 0).timestamp()
    assert next_due(every, monday, monday) == (hours and monday + hours * 3600)
    if hours or not said:
        assert how_often(every) == said
