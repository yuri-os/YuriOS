"""The budget governor (SPEC §17.3) — what makes always-on affordable.

An always-on loop with an unmetered model is a space heater. The governor
holds one number — tokens spent today against a daily cap — and at 1.0 her own
thinking stops: `prompts.utility` refuses the next call before it is made,
APPRAISE does not start work that would need one, and the ladder sheds IDLE and
DREAM to DORMANT. Conversation is never blocked — a governor that silences her
when you speak has failed at its one job — and neither is a message she already
owes you. The ledger is a file the dashboard renders; the day rolls at local
midnight on the injected clock.

Not a bill. Each request is debited in the server's own token counts where it
gave them and chars/4 where it did not, and one call can carry the day past the
cap: it stops the next call, not the one in flight.

A model on this machine costs nothing by the token, so its tokens are written
down beside the day (`local_tokens`) and not held against it, unless
`MIND_COUNT_LOCAL_TOKENS` says to.
"""
from __future__ import annotations

from contextlib import AbstractContextManager
import datetime
from pathlib import Path
from typing import Callable

from yurios.app.providers.usage import Spend, spending
from yurios.kernel.clock import Clock
from yurios.models import NONE, model_is_local

from .util import StateFile, day_of, dt_of, estimate_tokens, iso_of

#: Rolling window (days) over which repeated cap hits are counted for the UI.
RECENT_HIT_DAYS = 7


def cap_applies(cfg) -> bool:
    """Whether anything she runs on can spend the daily cap. With both of her
    models on this machine nothing can (SPEC §17.3), and a page that shows the
    cap anyway reads as a day she did not think in."""
    models = [m for m in (getattr(cfg, "chat_model", ""), getattr(cfg, "utility_model", ""))
              if m and m != NONE]
    return bool(getattr(cfg, "mind_count_local_tokens", False) or not models
                or not all(model_is_local(m) for m in models))


class BudgetGovernor:
    def __init__(self, state_dir: Path, clock: Clock, *, daily_tokens: int,
                 count_local: bool = False,
                 on_spent: Callable[[dict], None] | None = None):
        # Held here and written by the mind's state writer (§15.4): a debit
        # follows every model call, on the event loop, and a write there fsyncs.
        self.file = StateFile(state_dir / "budget.json")
        self.path = self.file.path
        self.clock = clock
        self.daily_tokens = max(1, daily_tokens)
        self.count_local = count_local
        self._on_spent = on_spent
        self._st: dict = self.file.load(None) or {}

    def _recent_hits(self, hits: list[str]) -> list[str]:
        """Unique `YYYY-MM-DD` dates within the last `RECENT_HIT_DAYS` days."""
        today = dt_of(self.clock.now()).date()
        cutoff = today - datetime.timedelta(days=RECENT_HIT_DAYS - 1)
        out: list[str] = []
        for raw in hits:
            try:
                d = datetime.date.fromisoformat(str(raw))
            except ValueError:
                continue
            if cutoff <= d <= today and str(raw) not in out:
                out.append(str(raw))
        return sorted(out)[-RECENT_HIT_DAYS:]

    def _state(self) -> dict:
        today = day_of(self.clock.now())
        if self._st.get("date") != today:
            # SPEC §17.3: the ledger rolls at local midnight. Rolling only
            # inside debit() left yesterday's spend on disk through a REST-only
            # day, and the debug page reads the file. Recent cap-hit dates stay
            # across midnight so the dashboard can show repeated cap hits.
            hits = self._recent_hits(list(self._st.get("hits") or []))
            self._st = {"date": today, "spent_tokens": 0, "calls": 0,
                        **({"hits": hits} if hits else {})}
            self.file.save(self._st)
        return self._st

    def meter(self) -> AbstractContextManager[Spend]:
        """Debit every model call made inside, each as it ends (§17.3)."""
        return spending(self.debit_tokens, lambda n: self.debit_tokens(n, local=True))

    def debit(self, prompt_text: str, reply_text: str = "", *, local: bool = False) -> None:
        self.debit_tokens(estimate_tokens(prompt_text) + estimate_tokens(reply_text),
                          local=local)

    def debit_tokens(self, tokens: int, *, local: bool = False) -> None:
        """Debit a size already counted — one request as its provider reported
        it (providers/usage.py), or a conversation turn she took on her own, such as an answer to another resident (SPEC §40.9), whose prompt the
        context meter measured rather than one this side holds as text. `local`:
        a model on this machine answered it."""
        st = self._state()
        was_spent = st["spent_tokens"] >= self.daily_tokens
        column = "local_tokens" if local and not self.count_local else "spent_tokens"
        st[column] = st.get(column, 0) + max(0, int(tokens))
        st["calls"] += 1
        tripped = not was_spent and st["spent_tokens"] >= self.daily_tokens
        if tripped:
            today = st["date"]
            hits = self._recent_hits([*(st.get("hits") or []), today])
            st["hits"] = hits
        self.file.save(st)
        if tripped and self._on_spent is not None:
            self._on_spent(self.snapshot())

    def reset(self) -> dict:
        """Zero today's spend by hand (SPEC §17.3).

        The cap is a guard against a runaway loop, and once the runaway is dealt
        with the rest of the day should not stay shed for it. The ledger keeps
        when it was reset and what it read, so a day that went through a reset
        says so; midnight rolls both away with the rest.
        """
        st = self._state()
        st.update(reset_at=iso_of(self.clock.now()), reset_from=st["spent_tokens"],
                  spent_tokens=0, calls=0)
        st.pop("local_tokens", None)
        self.file.save(st)
        return self.snapshot()

    def pressure(self) -> float:
        """0.0 = fresh day, ≥1.0 = the cap is spent (`spent`)."""
        return self._state()["spent_tokens"] / self.daily_tokens

    def spent(self) -> bool:
        """The day's tokens are gone: no more of her own thinking today."""
        return self.pressure() >= 1.0

    def snapshot(self) -> dict:
        st = self._state()
        hits = self._recent_hits(list(st.get("hits") or []))
        return {**st, "daily_tokens": self.daily_tokens,
                "pressure": round(self.pressure(), 3),
                "spent": self.spent(),
                "hits": hits,
                "recent_hits": len(hits)}
