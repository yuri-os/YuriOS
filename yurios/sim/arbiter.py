"""Per-World turn arbiter for resident social speech (SPEC §40.9).

Enforces:
  1. At most one active speaker per earshot cluster (connected components of
     residents within engine-determined earshot).
  2. Cap on peer-to-peer exchange length per cluster before requiring a break.
  3. Per-speaker cooldowns and a reply-loop breaker for repetitive ping-pong.
  4. Each character's own budget governor pressure (§17).
  5. Per-world unattended daily token budget cap (for exchanges when no user
     view is within earshot), rolling at local midnight on the injected clock.
  6. Per-world unattended turns per rolling hour (`WorldBudget`); 0 means
     residents do not talk to each other unless someone is listening.

Pure simulation control logic — depends only on ``yurios.kernel.clock`` so
``yurios/sim`` introduces zero upward dependencies or import cycles.
"""
from __future__ import annotations

import datetime
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from yurios.kernel.clock import Clock

_NORM_RE = re.compile(r"[^a-z0-9]+")


def _day_key(ts: float) -> str:
    return datetime.datetime.fromtimestamp(ts).strftime("%Y-%m-%d")


def _normalize_text(text: str) -> str:
    return _NORM_RE.sub(" ", (text or "").lower()).strip()


def _cluster_key(members: Iterable[str]) -> str:
    uniq = sorted({str(m).strip() for m in members if str(m).strip()})
    return ",".join(uniq)


@dataclass(frozen=True)
class ArbiterConfig:
    """Tuning knobs for one World's social TurnArbiter (SPEC §40.9)."""

    max_exchange_turns: int = 6
    speaker_cooldown_s: float = 4.0
    exchange_cooldown_s: float = 30.0
    max_loop_repeats: int = 2
    unattended_daily_tokens: int = 20_000
    char_budget_pressure_limit: float = 1.0
    max_unattended_turns_per_hour: int = 30


@dataclass(frozen=True)
class FloorDecision:
    """Result of requesting the speaking floor inside an earshot cluster."""

    granted: bool
    reason: str
    cluster_key: str


@dataclass
class _ClusterState:
    active_speaker: str | None = None
    exchange_turns: int = 0
    cooldown_until: float = 0.0
    recent_turns: list[tuple[str, str]] = field(default_factory=list)


class TurnArbiter:
    """One per World: coordinates social turns across earshot clusters (SPEC §40.9)."""

    def __init__(
        self,
        world_id: str,
        *,
        clock: Clock | None = None,
        config: ArbiterConfig | None = None,
    ) -> None:
        self.world_id = world_id
        self.clock: Clock = clock if clock is not None else Clock()
        self.config = config or ArbiterConfig()
        self._clusters: dict[str, _ClusterState] = {}
        self._active_by_speaker: dict[str, str] = {}
        self._last_spoke_at: dict[str, float] = {}
        self._budget_day: str = _day_key(self.clock.now())
        self._unattended_spent: int = 0
        self._unattended_turns: list[float] = []
        self._denials: list[dict[str, Any]] = []

    @staticmethod
    def compute_clusters(edges: Mapping[str, Iterable[str]]) -> dict[str, frozenset[str]]:
        """Partition resident ids into connected earshot clusters via union-find."""
        parent: dict[str, str] = {}

        def find(x: str) -> str:
            parent.setdefault(x, x)
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        def union(a: str, b: str) -> None:
            ra, rb = find(a), find(b)
            if ra != rb:
                if ra < rb:
                    parent[rb] = ra
                else:
                    parent[ra] = rb

        for node, neighbors in edges.items():
            if not node:
                continue
            find(node)
            for nb in neighbors:
                if nb and nb != node:
                    union(node, nb)

        groups: dict[str, set[str]] = {}
        for node in parent:
            groups.setdefault(find(node), set()).add(node)

        result: dict[str, frozenset[str]] = {}
        for members in groups.values():
            frozen = frozenset(members)
            for member in members:
                result[member] = frozen
        return result

    def _roll_budget(self) -> None:
        today = _day_key(self.clock.now())
        if today != self._budget_day:
            self._budget_day = today
            self._unattended_spent = 0

    def _deny(self, speaker_id: str, cluster_key: str, reason: str) -> FloorDecision:
        self._denials.append({
            "at": self.clock.now(),
            "speaker": speaker_id,
            "cluster": cluster_key,
            "reason": reason,
        })
        if len(self._denials) > 64:
            del self._denials[:-64]
        return FloorDecision(granted=False, reason=reason, cluster_key=cluster_key)

    def _active_conflict(self, speaker_id: str, members: set[str]) -> str | None:
        for other, _ckey in self._active_by_speaker.items():
            if other != speaker_id and other in members:
                return other
        return None

    def try_acquire_floor(
        self,
        speaker_id: str,
        cluster: Iterable[str],
        *,
        incoming_text: str = "",
        attended: bool = False,
        char_budget_pressure: float = 0.0,
    ) -> FloorDecision:
        """Attempt to claim the speaking floor for `speaker_id` in its earshot cluster."""
        now = self.clock.now()
        self._roll_budget()

        members = {str(m).strip() for m in cluster if str(m).strip()}
        members.add(speaker_id)
        ckey = _cluster_key(members)
        state = self._clusters.setdefault(ckey, _ClusterState())

        # 1. Per-character budget governor (§17)
        if char_budget_pressure >= self.config.char_budget_pressure_limit:
            return self._deny(speaker_id, ckey, "char_budget")

        # 2. Per-world unattended budget cap (§40.9)
        if not attended and self._unattended_spent >= self.config.unattended_daily_tokens:
            return self._deny(speaker_id, ckey, "unattended_budget")
        if not attended:
            self._unattended_turns = [t for t in self._unattended_turns if now - t < 3600.0]
            if len(self._unattended_turns) >= max(0, self.config.max_unattended_turns_per_hour):
                return self._deny(speaker_id, ckey, "unattended_rate")

        # 3. One speaker per earshot cluster (even if cluster membership drifted slightly)
        if state.active_speaker is not None and state.active_speaker != speaker_id:
            return self._deny(speaker_id, ckey, "cluster_busy")
        if self._active_conflict(speaker_id, members) is not None:
            return self._deny(speaker_id, ckey, "cluster_busy")
        if speaker_id in self._active_by_speaker:
            return self._deny(speaker_id, ckey, "speaker_busy")

        # 4. Cluster-level cooldown (after exchange cap or loop break)
        if now < state.cooldown_until:
            return self._deny(speaker_id, ckey, "exchange_cooldown")

        # Reset exchange counter once a natural lull has passed.
        last_any = max((self._last_spoke_at.get(m, 0.0) for m in members), default=0.0)
        if last_any > 0.0 and (now - last_any) >= self.config.exchange_cooldown_s:
            state.exchange_turns = 0
            state.recent_turns.clear()

        # 5. Per-speaker cooldown
        last_self = self._last_spoke_at.get(speaker_id, -1e18)
        if (now - last_self) < self.config.speaker_cooldown_s:
            return self._deny(speaker_id, ckey, "speaker_cooldown")

        # 6. Exchange length cap
        if state.exchange_turns >= self.config.max_exchange_turns:
            state.cooldown_until = now + self.config.exchange_cooldown_s
            state.exchange_turns = 0
            state.recent_turns.clear()
            return self._deny(speaker_id, ckey, "exchange_cap")

        # 7. Reply-loop breaker: repeated normalized utterance or rapid ping-pong loop
        norm_in = _normalize_text(incoming_text)
        if norm_in:
            repeats = sum(1 for _sp, txt in state.recent_turns[-8:] if txt == norm_in)
            if repeats >= self.config.max_loop_repeats:
                state.cooldown_until = now + self.config.exchange_cooldown_s
                state.exchange_turns = 0
                state.recent_turns.clear()
                return self._deny(speaker_id, ckey, "loop_breaker")

        state.active_speaker = speaker_id
        self._active_by_speaker[speaker_id] = ckey
        return FloorDecision(granted=True, reason="ok", cluster_key=ckey)

    def release_floor(
        self,
        speaker_id: str,
        *,
        spoken_text: str = "",
        estimated_tokens: int = 0,
        attended: bool = False,
        spoke: bool = True,
    ) -> None:
        """Release the speaking floor and record cooldown/exchange/budget accounting."""
        now = self.clock.now()
        self._roll_budget()
        ckey = self._active_by_speaker.pop(speaker_id, None)
        state = self._clusters.get(ckey) if ckey else None
        if state is not None and state.active_speaker == speaker_id:
            state.active_speaker = None
        if not spoke:
            return

        self._last_spoke_at[speaker_id] = now
        if state is not None:
            state.exchange_turns += 1
            norm = _normalize_text(spoken_text)
            if norm:
                state.recent_turns.append((speaker_id, norm))
                if len(state.recent_turns) > 16:
                    del state.recent_turns[:-16]
        if not attended:
            self._unattended_turns.append(now)
            tokens = max(0, int(estimated_tokens))
            if tokens == 0 and spoken_text:
                tokens = max(16, len(spoken_text) // 4)
            self._unattended_spent += tokens

    def note_user_speech(self, cluster: Iterable[str]) -> None:
        """Human participation resets the peer exchange cap & cooldown for that cluster."""
        members = {str(m).strip() for m in cluster if str(m).strip()}
        if not members:
            return
        for ckey, state in list(self._clusters.items()):
            cset = set(ckey.split(",")) if ckey else set()
            if cset & members:
                state.exchange_turns = 0
                state.cooldown_until = 0.0
                state.recent_turns.clear()

    def debit_unattended(self, tokens: int) -> None:
        """Manually debit unattended world tokens (for external callers/tests)."""
        self._roll_budget()
        self._unattended_spent += max(0, int(tokens))

    def unattended_remaining(self) -> int:
        self._roll_budget()
        return max(0, self.config.unattended_daily_tokens - self._unattended_spent)

    def snapshot(self) -> dict[str, Any]:
        """Diagnostic snapshot of active floors, unattended spend, and recent denials."""
        self._roll_budget()
        return {
            "world_id": self.world_id,
            "active_speakers": dict(self._active_by_speaker),
            "budget_day": self._budget_day,
            "unattended_spent": self._unattended_spent,
            "unattended_daily_tokens": self.config.unattended_daily_tokens,
            "unattended_turns_last_hour": sum(
                1 for t in self._unattended_turns if self.clock.now() - t < 3600.0),
            "max_unattended_turns_per_hour": self.config.max_unattended_turns_per_hour,
            "recent_denials": list(self._denials[-10:]),
        }
