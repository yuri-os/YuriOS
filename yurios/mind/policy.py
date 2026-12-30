"""Activity states + the two salience gates (SPEC §17, §18).

ENGAGED · IDLE · DORMANT · DREAM govern cadence and the permitted model tier —
the single most important cost control in an always-on mind. The preempt
overrides everything: a user turn pulls the loop straight to ENGAGED from any
state. Everything else is a slow drift *down* the cost ladder.

Gate 1 (salience-to-act) is crossed often and cheaply — pure heuristics, never
a model call, because it runs every tick. Gate 2 (salience-to-interrupt) is
crossed rarely, and only after deliberate work has already happened. Collapsing
the two gates is precisely Clippy (→ ch. 18).
"""
from __future__ import annotations

import datetime
from dataclasses import dataclass, field
from pathlib import Path

from yurios.kernel.clock import Clock

from .goals import STEP_GOAL_PRIORITY
from .util import StateFile, dt_of, iso_of, jsonl_append, ts_of_iso

ENGAGED, IDLE, DORMANT, DREAM = "ENGAGED", "IDLE", "DORMANT", "DREAM"


class ActivityController:
    """SPEC §17.1: the state ladder, persisted so a restart resumes in place."""

    def __init__(self, state_dir: Path, clock: Clock, cfg,
                 trace_dir: Path | None = None):
        self.clock = clock
        self.cfg = cfg
        # Written by the mind's state writer, off the event loop (§15.4).
        self.file = StateFile(state_dir / "activity.json")
        self.path = self.file.path
        st = self.file.load(None) or {}
        self.state: str = st.get("state", IDLE)
        self.last_user_msg: float | None = st.get("last_user_msg")
        # `activity.json` answers "where is she now"; this answers "where has she
        # been", which is the question the debug page asks. It is a separate file
        # because the snapshot is rewritten every tick and a log must not be.
        self.log_path = (Path(trace_dir) / "activity.jsonl") if trace_dir else None
        self._logged = self.state       # a restart in place is not a transition
        if self.log_path is not None and not self.log_path.exists():
            self._append(None, "boot")  # the timeline always has an origin point

    def _append(self, previous: str | None, reason: str) -> None:
        if self.log_path is None:
            return
        jsonl_append(self.log_path, {
            "ts": iso_of(self.clock.now()), "at": self.clock.now(),
            "from": previous, "to": self.state, "reason": reason,
            "cadence_s": self.cadence(), "last_user_msg": self.last_user_msg,
        }, max_bytes=getattr(self.cfg, "mind_activity_log_max_bytes", None),
            durable=False)                   # a record (§24.2)

    def _persist(self, *, reason: str = "tick") -> None:
        self.file.save({"state": self.state,
                        "cadence_s": self.cadence(),
                        "last_user_msg": self.last_user_msg})
        # The snapshot above is rewritten on every tick; the log below is
        # appended only when the ladder actually moved, or the timeline would be
        # one row per heartbeat and say nothing.
        if self.state == self._logged:
            return
        previous, self._logged = self._logged, self.state
        self._append(previous, reason)

    def preempt_engaged(self) -> None:
        """A user turn, from ANY state, mid-tick if necessary (SPEC §17.2)."""
        self.state = ENGAGED
        self.last_user_msg = self.clock.now()
        self._persist(reason="user_turn")

    def update(self, *, dream_backlog: bool, budget_pressure: float) -> str:
        """REGULATE's half: drift down the cost ladder (SPEC §17.1)."""
        now = self.clock.now()
        since_msg = (now - self.last_user_msg) if self.last_user_msg else float("inf")

        # Each rung names why it fired. The cascade falls through, so the last
        # one to fire is the one that decided where she ended up.
        reason = "tick"
        if self.state == ENGAGED and since_msg > self.cfg.mind_engaged_timeout_s:
            self.state, reason = IDLE, "engaged_timeout"
        if self.state == IDLE and since_msg > self.cfg.mind_idle_timeout_s:
            self.state, reason = DORMANT, "idle_timeout"
        spent = budget_pressure >= 1.0
        if (self.state == DORMANT and dream_backlog and not spent
                and self._in_dream_window(now)):
            self.state, reason = DREAM, "dream_window"
        if self.state == DREAM and not dream_backlog:
            self.state, reason = DORMANT, "dream_done"
        # budget pressure sheds the expensive states (SPEC §17.3 → REGULATE)
        if spent and self.state in (IDLE, DREAM):
            self.state, reason = DORMANT, "budget_pressure"
        self._persist(reason=reason)
        return self.state

    def _in_dream_window(self, now: float) -> bool:
        h = dt_of(now).hour
        lo, hi = self.cfg.mind_dream_start_hour, self.cfg.mind_dream_end_hour
        return lo <= h < hi if lo <= hi else (h >= lo or h < hi)

    def cadence(self) -> float:
        return {ENGAGED: self.cfg.mind_engaged_cadence_s,
                IDLE: self.cfg.mind_idle_cadence_s,
                DORMANT: self.cfg.mind_dormant_cadence_s,
                DREAM: self.cfg.mind_dream_cadence_s}[self.state]


# --- Gate 1: salience-to-act (SPEC §18.1) --------------------------------------

@dataclass
class Appraisal:
    subject: object          # Signal | Goal | str ("dream", "self_talk", …)
    kind: str                # 'signal' | 'goal' | 'dream' | 'impulse'
    score: float
    why: str
    blocked: bool = False    # trace only, even when gate 1 is set to zero


SIGNAL_BASE = {
    "user_message": 1.0,      # nothing is more salient than the person speaking
    "turn_committed": 0.85,   # her own conversation, to reflect over
    "user_present": 0.95,
    "selfedit_decision": 0.9,
    "task_completion": 0.8,
    "suspend_gap": 0.75,
    "timer": 0.9,             # a timer is a promise — it preempts rest
    "wakeup": 0.5,
    "fs_event": 0.45,
    "user_absent": 0.2,
    # Embodied 3D world perception signals (SPEC §40.8) — deterministic, zero LLM calls
    "user_nearby": 0.72,
    "intent_outcome": 0.65,
    "world_closing": 0.6,
    "world_event": 0.5,
    "world_arrived": 0.45,
    "world_left": 0.35,
    # Social world speech (SPEC §40.9) — deterministic, zero LLM calls
    "heard_speech": 0.68,
}


def appraise_signal(sig, *, surprise: float = 0.0) -> Appraisal:
    base = SIGNAL_BASE.get(sig.type, 0.3)
    if sig.type == "intent_outcome" and sig.payload.get("status") not in (None, "done"):
        base = min(1.0, base + 0.15)
    elif sig.type == "heard_speech":
        if sig.payload.get("overheard"):
            base = 0.28   # overheard speech addressed to someone else: low salience (§40.9)
        elif sig.payload.get("addressed"):
            base = 0.78
    score = min(1.0, base + 0.3 * surprise)
    return Appraisal(sig, "signal", score, f"{sig.type} (surprise={surprise:.2f})")


def appraise_goal(goal, clock: Clock) -> Appraisal:
    score = goal.priority * 0.6
    why = f"priority {goal.priority}"
    # Block tasks historically carry 0.5, below the default action gate
    # even with an empty desk. Give them the same chance as self-filed tasks.
    if (goal.priority == 0.5 and goal.kind == "task"
            and goal.provenance.startswith("block:")):
        score = STEP_GOAL_PRIORITY * 0.6
        why += ", block task at self-filed priority"
    if goal.dated and goal.is_due(clock):     # a shelf life is not due-ness (§18.2)
        score += 0.35
        why += ", due soon"
    if goal.is_stale(clock) and goal.commitment == "blind":
        score += 0.2
        why += ", blind commitment defends it"
    return Appraisal(goal, "goal", min(1.0, score), why)


# --- Gate 2: salience-to-interrupt (SPEC §18.2) ---------------------------------

@dataclass
class InterruptDecision:
    score: float
    threshold: float
    outcome: str             # SILENT | SUGGEST | SPEAK
    factors: dict = field(default_factory=dict)


#: Quiet hours, local, as (start, end): between them nothing she initiates goes
#: out (SPEC §18.2). A gate, not a weight. The default pair; the owner's is
#: `MIND_QUIET_START_HOUR` / `MIND_QUIET_END_HOUR`, and the same hour twice is none.
QUIET = (22, 9)


def quiet_window(cfg) -> tuple[int, int]:
    """The owner's quiet hours, as clock hours."""
    return (int(getattr(cfg, "mind_quiet_start_hour", QUIET[0])) % 24,
            int(getattr(cfg, "mind_quiet_end_hour", QUIET[1])) % 24)


def quiet_hour(ts: float, quiet: tuple[int, int] = QUIET) -> bool:
    start, end = quiet
    h = dt_of(ts).hour
    return start <= h < end if start <= end else (h >= start or h < end)


#: Default minimum gap between two unsolicited reach-outs (SPEC §18.2).
#: Overridable via `MIND_REACH_OUT_GAP_S` (0 = no gap).
REACH_OUT_GAP_S = 300.0

#: Default window before decided words are refreshed in the present tense
#: (SPEC §18.2b). Overridable via `MIND_WORDS_KEEP_H` (0 = never stale).
WORDS_KEEP_S = 72 * 3600.0


#: They said something this recently: they are up, whatever the hour.
AWAKE_S = 1800.0


def awake(last_user_message: str | None, now: float) -> bool:
    """Whether they are up and talking to her (SPEC §18.2). Quiet hours are for
    not waking someone; held against the person she was talking to, they kept
    her message until a morning when nobody was there, night after night."""
    try:
        since = now - ts_of_iso(str(last_user_message))
    except (TypeError, ValueError):
        return False
    return -60.0 <= since <= AWAKE_S


def next_open(ts: float, quiet: tuple[int, int] = QUIET) -> float:
    """When a hard gate that is shut at `ts` next opens.

    Inside quiet hours that is their end. Otherwise it is the daily cap, which
    rolls at local midnight — or when quiet hours end, if midnight is in them.
    A decided message held by either is looked at again at that moment rather
    than on the next hourly reconsideration after it.
    """
    at = dt_of(ts)
    if not quiet_hour(ts, quiet):
        at = at.replace(hour=0, minute=0, second=0, microsecond=0) + datetime.timedelta(days=1)
        if not quiet_hour(at.timestamp(), quiet):
            return at.timestamp()
    end = at.replace(hour=quiet[1], minute=0, second=0, microsecond=0)
    return (end if end > at else end + datetime.timedelta(days=1)).timestamp()


def score_interrupt(*, clock: Clock,
                    relevance: float,
                    time_sensitivity: float,
                    last_contact_out: float | None,
                    interrupts_today: int,
                    max_interrupts_per_day: int,
                    threshold: float,
                    waiting_hours: float = 0.0,
                    decided: bool = False,
                    awake: bool = False,
                    quiet: tuple[int, int] = QUIET) -> InterruptDecision:
    """Gate 2. `decided` is a message already chosen — hers from a goal step
    (`tell_them`, SPEC §18.2b), or a check-in the owner set the interval of
    (§18.2d): the score no longer rules on it, and the two hard gates — quiet
    hours and the daily cap — still do. `awake` is them
    talking to her now, when no hour is a quiet one."""
    now = clock.now()
    hours_since_contact = ((now - last_contact_out) / 3600
                           if last_contact_out else 48.0)
    contact_license = min(1.0, hours_since_contact / 24.0)  # quiet → more license

    # don't ping at 3am — unless they are the one up talking to her at 3am
    availability = 0.15 if quiet_hour(now, quiet) and not awake else 1.0
    welcome = max(0.0, 1.0 - interrupts_today / max(1, max_interrupts_per_day))

    # An undated intention otherwise tops out at 0.72, below the default
    # threshold even at maximum relevance. Waiting earns a bounded opportunity,
    # independent of how often the heartbeat retries it (SPEC §18.2).
    waiting_credit = 0.20 * min(1.0, max(0.0, waiting_hours) / 24.0)
    score = min(1.0, 0.30 * relevance + 0.35 * time_sensitivity
                + 0.10 * contact_license + 0.15 * availability + 0.10 * welcome
                + waiting_credit)
    if interrupts_today >= max_interrupts_per_day:
        score = 0.0                                          # the hard daily cap

    capped = interrupts_today >= max_interrupts_per_day
    if availability < 0.5 or capped:
        outcome = "SILENT"   # the two hard gates, whoever is asking
    elif decided:
        # She already made the judgement the score stands in for. It goes as
        # a line in the chat, never aloud: she chose the words, not the moment.
        outcome = "SUGGEST"
    elif score < threshold:
        outcome = "SILENT"   # THE DEFAULT
    elif score < threshold + 0.1:
        outcome = "SUGGEST"  # a soft line in the journal/chat, never spoken aloud
    else:
        outcome = "SPEAK"
    return InterruptDecision(round(score, 3), threshold, outcome, {
        "relevance": relevance, "time_sensitivity": time_sensitivity,
        "contact_license": round(contact_license, 2),
        "availability": availability, "welcome": round(welcome, 2),
        "interrupts_today": interrupts_today,
        "waiting_credit": round(waiting_credit, 3),
        "decided": decided, "awake": awake,
    })
