"""DREAM consolidation (SPEC §21) — she wakes changed by yesterday.

Build #1 shipped `MemoryStore.consolidate()` as a stub with a note: "arrives
with the tick loop in Build #5." This is that arrival. Overnight — in the DREAM
activity state, entered from DORMANT inside the configured window — the day's
episodic journal is compacted into semantic memory: each finished day is
summarised down to the few durable facts worth keeping, deduped against what's
already known, appended to `memory/semantic/facts.md`, and indexed at high
salience so recall prefers the distilled fact over the raw exchange.

Three disciplines make it safe to run unattended:
  * **Oldest-first and resumable.** Progress lives in
    `state/dream_progress.json`; a night that runs out of budget leaves a
    backlog, not an overrun, and the next DREAM tick picks up where it stopped.
  * **Budget-capped per tick, but always forward.** Consolidation is the biggest
    local-token job in the system; each tick chews what its token budget allows
    and yields — while always taking the oldest day, however big, so the backlog
    can never wedge behind one outsized journal.
  * **Never today's live journal.** Only finished days consolidate — the file
    still being written is not a day yet.

The summariser is the same utility model the partner-model extractor uses
(local-tier by policy); offline it degrades to a keep-the-flagged-lines
heuristic, so the pass still runs with no model at all.
"""
from __future__ import annotations

import asyncio
import logging
import re
from typing import Awaitable, Callable

from yurios import activity
from yurios.kernel.clock import Clock
from yurios.app import vaultgit
from yurios.app.core.untrusted import clip
from yurios.app.memory import policy as gov
from yurios.app.memory.index import embed_rows
from yurios.app.providers.admission import InferenceBusy
from yurios.app.providers.gguf import ModelNotReady

from .util import StateFile, day_of, utc_iso_of
from .journal import is_canonical_day
from .vaultio import MindVault
from .withheld import Withheld

log = logging.getLogger("mind.dream")

UtilityCall = Callable[[list[dict]], Awaitable[str]]

SUMMARISE_SYSTEM = (
    "From this day's journal, list the 0-5 durable facts worth keeping "
    "long-term — things that will still matter in a month. One per line, no "
    "bullets, no preamble. Facts about them, the relationship, or the world "
    "— not that a diary was written, a picture was made, a file was edited, "
    "the machine was off, or a night was folded. Lines marked [peer] are speech from another resident, not the "
    "human user. Exclude roleplay, fiction, temporary moods and superseded preferences. "
    "Always name that resident explicitly and never attribute "
    "their statements to the user. If nothing durable happened output NOTHING "
    "and nothing else.")

#: Night bookkeeping the summariser used to store as if it were about *them*.
#: "folded a note" is a real event; "folded the day into what I keep" is not.
_BOOKKEEPING = (
    "into what i keep",
    "into what she keep",
    "into kept memory",
    "into the kept",
    "into her kept",
    "wrote a diary",
    "diary entry for",
    "a diary entry",
    "dream picture",
    "picture of her dream",
    "had it made",
    "had a picture made",
    "slept on it",
    "unconsolidated",
    "kept-memory",
    "catch up on the night",
    "machine slept",
    "hours offline",
    "consolidated",
    "skills installed",
    ".md",                # which file she edited is her desk's business
)

#: Journal lines that are the machinery talking (SPEC §21). They are true and they
#: belong in the diary, but the summariser made them facts about a life: "The
#: machine slept about 1941.2 hours", "Yuri decided to wait until 09:00".
_PROCESS_LINE = re.compile(
    r"^### \d\d:\d\d  \[she\] (?:the machine slept|reached for |worked on: |edited a note"
    r"|wrote up |wrote a note|kept a note|slept on it|cleared: |what I decided to tell "
    r"|decided to tell |wanted to reach |still holding the picture|didn't send what "
    r"|let go of what I was going to tell |…and they should hear|finished something I'd started"
    r"|put on my list|finished: |back to: )[^\n]*\n?", re.M)


def for_facts(text: str) -> str:
    """A day's journal without its bookkeeping: what the summariser is shown."""
    return _PROCESS_LINE.sub("", text or "")


def keep_fact(text: str) -> bool:
    """True when a summariser line is a durable fact, not night process (SPEC §21)."""
    fact = (text or "").strip().strip("-• ").strip()
    if len(fact) <= 3:
        return False
    if fact.upper() == "NOTHING" or fact.upper().startswith("NOTHING"):
        return False
    low = fact.lower()
    return not any(p in low for p in _BOOKKEEPING)


class _Metered:
    """The mind's utility call, in the shape the memory store asks for."""

    def __init__(self, call: UtilityCall):
        self.complete = call


class ConsolidationReport:
    def __init__(self):
        self.days_processed: list[str] = []
        self.facts_added = 0
        self.exhausted_budget = False
        self.nothing_to_do = False
        self.user_md_rewritten = False


class DreamConsolidator:
    def __init__(self, vault: MindVault, store, clock: Clock, *,
                 utility: UtilityCall | None = None):
        self.vault = vault
        self.store = store               # the Build #1 FileMemoryStore
        self.clock = clock
        self.utility = utility
        self.progress_file = StateFile(vault.vault / "state" / "dream_progress.json")
        self.episodic = vault.vault / "memory" / "episodic"

    # ---------------------------------------------------------------- backlog

    def backlog(self) -> list[str]:
        """Finished days not yet consolidated, oldest first."""
        progress = self.progress_file.load({}) or {}
        done = set(progress.get("consolidated_days", []))
        today = day_of(self.clock.now())
        days = sorted(p.stem for p in self.episodic.glob("*.md")
                      if is_canonical_day(p.stem) and p.stem < today)
        return [d for d in days if d not in done]

    def progress_summary(self) -> dict:
        """Days already folded — what the debug card reads for this job.

        The runner's ledger does not own consolidate (`owns_ledger`); without
        this overlay the Dreams page reports a month of nights as never run.
        """
        progress = self.progress_file.load({}) or {}
        done = list(progress.get("consolidated_days") or [])
        out: dict = {"days": len(done)}
        if done:
            # No clock on the progress file. The last night it marked, or the
            # newest day it folded, is the closest the card can name until the
            # runner records a real last_run.
            # max, not `or`: a stale partner_evolved_on must not hide a newer
            # folded day.
            out["last_run"] = max(filter(None, [progress.get("partner_evolved_on"),
                                                max(done)]))
            out["last_result"] = f"{len(done)} day(s) folded into kept memory"
        return out

    def partner_backlog(self) -> list[str]:
        """One partner rewrite per calendar night, even without a journal (§21)."""
        needs_evolution = getattr(self.store, "partner_evolution_pending", None)
        if not callable(needs_evolution) or not needs_evolution():
            return []
        progress = self.progress_file.load({}) or {}
        if progress.get("partner_evolved_on") == day_of(self.clock.now()):
            return []
        return [day_of(self.clock.now() - 86400.0)]

    # ------------------------------------------------------------ consolidate

    async def consolidate(self, *, token_budget: int = 40000) -> ConsolidationReport:
        report = ConsolidationReport()
        pending = self.backlog()
        if not pending:
            await self._evolve_partner(report)
            report.nothing_to_do = not report.user_md_rewritten
            return report

        progress = self.progress_file.load({}) or {}
        done_days: list[str] = progress.get("consolidated_days", [])
        spent = 0
        for day in pending:                       # oldest first
            text = (self.episodic / f"{day}.md").read_text(encoding="utf-8")
            text = gov.clean(self.vault.vault, text)
            cost = max(64, len(text) // 4)
            # `spent` is 0 only on the first day, which always runs however big
            # it is: a single day larger than the whole budget must still make
            # progress, or the backlog wedges on it and every DREAM tick from
            # then on re-breaks against the same file forever. The summariser
            # truncates its prompt anyway, so an oversized day costs a bounded
            # call, not a proportional one — the budget caps the *rest* of the
            # night, it is not a veto on the oldest day.
            if spent and spent + cost > token_budget:
                report.exhausted_budget = True
                break
            facts = await self._summarise_day(day, text) if text.strip() else []
            if facts:
                # Model and embedding may yield to a correction. Recheck before
                # filing, under the same lock as the owner (SPEC §42).
                # The facts are kept either way. Without vectors (memory search
                # off, its server away) they are indexed once there are some.
                vecs = await asyncio.to_thread(
                    embed_rows, self.store.index, self.store.embedder, facts, day)
                count = await asyncio.to_thread(self._file, day, text, facts, vecs)
                if count is None:
                    break  # revisit this day with fresh evidence on the next pass
                report.facts_added += count
            done_days.append(day)
            report.days_processed.append(day)
            spent += cost

        if report.days_processed:                 # a night that consolidated
            progress["consolidated_days"] = done_days
            self.progress_file.save(progress)
            self.vault.mark_dirty()
        try:
            await self._evolve_partner(report)
        except Withheld:
            # The days above are folded and marked. What was not reached keeps
            # its own place in the backlog (`partner_backlog`), so a night that
            # did some work still says so.
            if not report.days_processed:
                raise
        return report

    def _file(self, day, text, facts, vecs) -> int | None:
        with vaultgit.file_lock(self.vault.vault / "soul/USER.md"):
            policy = gov.Policy(self.vault.vault)
            if policy.clean(text) != text:
                return None
            path = "memory/semantic/facts.md"
            existing = self.vault.read(path).lower()
            added = 0
            for fact, vec in zip(facts, vecs or [None] * len(facts), strict=True):
                if not policy.may_learn(fact) or fact.lower() in existing:
                    continue
                self.vault.append(path, f"- ({day}) {fact}\n")
                existing += fact.lower() + "\n"
                if vec is not None:
                    self.store.index.upsert(
                        id=gov.key("fact", fact), kind="fact", text=fact, source_path=path,
                        source_span="", salience=2.0, created_at=utc_iso_of(self.clock.now()),
                        embedding=vec)
                added += 1
            if added and (notify := getattr(self.store, "on_change", None)):
                notify()
            return added

    async def _evolve_partner(self, report: ConsolidationReport) -> None:
        """USER.md is a living model, not a log. Compact it whenever DREAM
        runs — even a quiet night — so a frozen early-phase and a contradicting
        pair of bullets cannot wait for the next extracted fact to move.

        SPEC §21, §40.9: non-user peer-resident exchanges are excluded from
        USER.md evolution — a day containing only `[peer]` exchanges never
        counts toward `days_together` or writes into `USER.md`."""
        evolve = getattr(self.store, "evolve_partner", None)
        if not callable(evolve):
            return
        user_days = getattr(self.store, "user_journal_days", None)
        if callable(user_days):
            days = int(user_days())
        else:
            days = sum(1 for _ in self.episodic.glob("*.md"))
        # Its model calls are hers, made at night: the mind's meter, not the
        # store's own line to the same model (§17.3).
        kw = {"utility": _Metered(self.utility)} if self.utility is not None else {}
        if days > 0 and await evolve(days_together=days, **kw):
            report.user_md_rewritten = True
        elif days == 0 and getattr(self.store, "partner_evolution_pending", lambda: False)():
            if await evolve(days_together=0, **kw):
                report.user_md_rewritten = True
        progress = self.progress_file.load({}) or {}
        progress["partner_evolved_on"] = day_of(self.clock.now())
        self.progress_file.save(progress)
        self.vault.mark_dirty()

    async def _summarise_day(self, day: str, text: str) -> list[str]:
        if self.utility is None:
            # offline heuristic: keep the lines someone flagged as worth keeping
            lines = [l for l in text.splitlines() if l.startswith("### ")]
            keep = [l.split("  ", 1)[-1] for l in lines if "remember" in l.lower()]
            return [k for k in keep if keep_fact(k)][:5]
        text = for_facts(text)
        if not any(line.strip() and not line.startswith("# ") for line in text.splitlines()):
            return []                       # a day of nothing but bookkeeping
        material = clip(text, 6000)
        try:
            raw = await self.utility([
                {"role": "system", "content": SUMMARISE_SYSTEM},
                {"role": "user", "content": f"Journal for {day}:\n{material}"}])
            facts = [l.strip("-• ").strip() for l in raw.splitlines() if l.strip()]
            return [f for f in facts if keep_fact(f)][:5]
        except (InferenceBusy, ModelNotReady, activity.Denied):
            # Raised, not swallowed: an empty answer here marks the day
            # consolidated, and a model still loading (§2.4), or a pause that
            # landed partway (§44.6), would cost that day's facts for good.
            raise
        except Exception:  # noqa: BLE001 — a failed night leaves the backlog intact
            log.exception("DREAM summarise failed for %s", day)
            return []
