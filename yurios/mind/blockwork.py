"""Blocks in the mind: when one is due, and one run of it (SPEC §41.2, §41.3).

A block is a standing evaluation (`yurios/blocks/`). This module is the half
that needs a mind: deciding in APPRAISE whether a block is due — from its
ledger and the stats, with no model, so "every 12 turns" costs nothing to
check — and, in ACT, one run of it:

    gather   what it reads: the journal since it last looked, USER.md, its
             own state and notes, other blocks' state, the stats
    ask      the utility model, through the same seam as every mind prompt
             (recorded, budgeted, yields to a conversation — §17.4)
    judge    the six guards (`blocks/state.py`): nothing the model says is
             written until it has passed them
    apply    state · history · notes · phase line · goal · tell · skill ·
             proposal · a `block` event · a journal line when something moved

Two lanes, one run. The day lane is an intention (`block:<name>`) the tick
chooses like any other; the night lane is a `BlockJob` on the DREAM roster for
blocks with `trigger.night`, so it gets the night's lock, ladder and budget.

A failed run leaves no trace — no state, no notes, no line — and waits out the
night's backoff (§21.2) before it is due again. A dry run makes the same calls
and writes nothing.
"""
from __future__ import annotations

import json
import logging
import re
from contextlib import nullcontext
from dataclasses import dataclass, field
from pathlib import Path

from yurios.app.memory import policy as gov
from yurios import blocks
from yurios.app.core.soul import apply_macros
from yurios.app.core.untrusted import mend
from yurios.app.memory import governance, partner
from yurios.app.providers.gguf import ModelNotReady
from yurios.blocks import Block, BlockSpec
from yurios.blocks import state as bstate
from yurios.blocks.report import describe
from yurios.blocks import stats as bstats
from yurios.blocks.store import (append_note, notes_rel, read_notes, read_state,
                                 state_text)
from yurios.blocks.template import render
from yurios.kernel import correlate

from . import handwork, prompts
from .dreamjobs.builtins import DreamJob
from .dreamjobs.context import Exchange, JobReport, relabel
from .goals import STEP_GOAL_PRIORITY, echoes
from .hands import READ_ONLY, Hands, Offer
from .policy import Appraisal
from .util import day_of, iso_of
from .vaultio import MindVault


class Replaced(LookupError):
    """An answer to a parked stage that is no longer the one waiting."""

    def __init__(self, name: str, waiting: dict | None, message: str = ""):
        self.waiting = waiting
        super().__init__(
            message or (
                f"that question was replaced — {name} now asks about "
                f"{waiting.get('to')}; answer that one" if waiting
                else f"{name} has nothing waiting for you any more"))


log = logging.getLogger("mind.blocks")

#: Retry backoff for a failing block, the night's numbers (§21.2).
RETRY_AFTER_S = 600.0
RETRY_CAP_S = 6 * 3600.0
#: What a due block scores in APPRAISE, before its priority: above gate 1, and
#: below a landed timer or a handed document — a relationship evaluation is
#: never more urgent than something someone is waiting for (§41.2).
BASE_SCORE = 0.45
#: The hands a block may be offered, by the write each one serves (§41.6).
HAND_WRITES = {
    "notes": ("read_note", "list_notes", "write_note", "append_note", "edit_note",
              "count_note_lines"),
    "research": ("web_search", "read_page", "research"),
    "skills": ("read_skill", "write_skill"),
}
READ_ALWAYS = ("read_note", "list_notes", "read_skill")

QUOTE_RULE = """\
a list of short quotes, copied exactly from the journal above, \
that show what you are judging on. A change of stage, or a newly met flag, \
happens only with a quote that is really there. Quote what was said, not \
a summary of it."""

OUTPUT_CONTRACT = """\
Answer with ONE JSON object and nothing else. Its keys:
{keys}
- "evidence": {evidence}
{extras}Leave a variable out to keep it as it is."""


@dataclass
class BlockRun:
    name: str
    lane: str
    dry_run: bool
    system: str = ""
    user: str = ""
    completion: str = ""
    judgement: dict | None = None
    before: dict = field(default_factory=dict)
    after: dict = field(default_factory=dict)
    result: str = ""
    failed: str = ""
    journal: list[str] = field(default_factory=list)
    gathered: str = ""
    stale: bool = False

    @property
    def moved(self) -> bool:
        j = self.judgement or {}
        return bool(j.get("moves") or j.get("pending"))

    def as_dict(self) -> dict:
        return {"name": self.name, "lane": self.lane, "dry_run": self.dry_run,
                "system": self.system, "user": self.user,
                "completion": self.completion, "judgement": self.judgement,
                "before": self.before, "after": self.after,
                "result": self.result, "failed": self.failed,
                "journal": self.journal, "gathered": self.gathered,
                "stale": self.stale}


class BlockEngine:
    """The per-character half that is not a file: backoff, seen signals."""

    def __init__(self, loop):
        self.loop = loop
        self._failing: dict[str, tuple[int, float]] = {}
        self._pending_signals: dict[str, set[str]] = {}
        self._running: set[str] = set()

    @property
    def running(self) -> str:
        return next(iter(self._running), "")

    @property
    def vault(self) -> Path:
        return Path(self.loop.cfg.vault_dir)

    @property
    def enabled(self) -> bool:
        cfg = self.loop.cfg
        return bool(getattr(cfg, "blocks_enabled", True)
                    and getattr(cfg, "utility_enabled", True))

    def blocks(self) -> list[Block]:
        try:
            return blocks.load(self.vault)
        except Exception:  # noqa: BLE001 — a broken folder is not a dead tick
            log.exception("blocks could not be read")
            return []

    def saw(self, signal_type: str) -> None:
        """Record a signal for every enabled block that listens to it; cleared
        per block only when that block actually runs, not when APPRAISE merely
        scores it (a higher-priority act or ENGAGED must not lose the signal)."""
        for block in self.blocks():
            if block.spec is not None and block.spec.enabled \
                    and signal_type in block.spec.trigger.on_signal:
                self._pending_signals.setdefault(block.name, set()).add(signal_type)

    # ----------------------------------------------------------- backoff

    def retry_at(self, name: str) -> float:
        failing = self._failing.get(name)
        if failing is None or self.loop.clock.now() >= failing[1]:
            return 0.0
        return failing[1]

    def failed(self, name: str) -> None:
        count = self._failing.get(name, (0, 0.0))[0] + 1
        wait = min(RETRY_CAP_S, RETRY_AFTER_S * 2 ** (count - 1))
        self._failing[name] = (count, self.loop.clock.now() + wait)

    def succeeded(self, name: str) -> None:
        self._failing.pop(name, None)

    # --------------------------------------------------------------- due

    def house_cap(self) -> int:
        """`MIND_BLOCK_RUNS_PER_DAY`: runs a day by every block together (§41.2)."""
        return max(1, int(getattr(self.loop.cfg, "mind_block_runs_per_day", 8) or 8))

    def runs_cap(self, spec) -> int:
        return max(1, min(spec.max_runs_per_day, self.house_cap()))

    def due(self, block: Block, *, lane: str = "day",
            now: float | None = None) -> tuple[bool, str]:
        """Whether a block runs now, and why or why not — no model (§41.2)."""
        spec = block.spec
        if spec is None:
            return False, f"broken: {block.error}"
        if not spec.enabled:
            return False, "disabled"
        now = self.loop.clock.now() if now is None else now
        state = read_state(self.vault, spec, now=now)
        ledger = state["ledger"]
        t = spec.trigger
        if bstate.held(spec, state):
            return False, "you chose it — it stays until you set it back to auto"
        if ledger.get("finished"):
            return False, "done (a one-off that has run)"
        if self.retry_at(spec.name):
            return False, "waiting out a failure"
        today = day_of(now)
        runs = int((ledger.get("runs") or {}).get(today, 0))
        if runs >= self.runs_cap(spec):
            return False, f"ran {runs} times today (cap {self.runs_cap(spec)})"
        last = float(ledger.get("last_run") or 0)
        if last and now - last < t.min_gap:
            return False, "too soon since the last run"
        # The house ceiling is one allowance shared by every block, not a copy
        # of it each: compared with this block's own ledger it let five blocks
        # make five times the runs the setting promised.
        total = blocks.runs_on(self.vault, today)
        if total >= self.house_cap():
            return False, (f"the house's {self.house_cap()} block runs today are "
                           f"spent ({total}, every block together)")
        if lane == "night":
            if not t.night:
                return False, "not a night block"
            if ledger.get("night_day") == day_of(now - 86400):
                return False, "tonight's run is done"
            return True, "the night's run"
        stats = bstats.compute(self.vault, now, ledger=ledger,
                               installed_at=state["installed_at"])
        one_off_done = bool(ledger.get("one_off_done"))
        if not one_off_done and t.once is not None and now >= t.once:
            return True, "its one-off time has come"
        if not one_off_done and t.after is not None and now >= float(state["installed_at"]) + t.after:
            return True, "its one-off delay has passed"
        if t.turns and stats["stats.turns_since_run"] >= t.turns:
            return True, f"{stats['stats.turns_since_run']} turns since it last looked"
        idle = False
        if t.every:
            base = last or float(state["installed_at"])
            if now - base >= t.every:
                if stats["stats.turns_since_run"] >= 1:
                    return True, "its interval has passed, with something new to read"
                idle = True
        pending_sigs = self._pending_signals.get(spec.name, ())
        hit = [s for s in t.on_signal if s in pending_sigs]
        if hit:
            return True, f"signal: {', '.join(hit)}"
        if idle:
            return False, "its interval has passed, but nothing new has been said"
        return False, "not yet — next " + self.next_due(block)

    def next_due(self, block: Block) -> str:
        """The debug page's "next in 5 turns · or 21:40 · or tonight"."""
        spec = block.spec
        if spec is None or not spec.enabled:
            return ""
        now = self.loop.clock.now()
        state = read_state(self.vault, spec, now=now)
        ledger = state["ledger"]
        if bstate.held(spec, state):
            return "when you set it back to auto"
        if ledger.get("finished"):
            return "done"
        t = spec.trigger
        parts: list[str] = []
        if t.turns:
            stats = bstats.compute(self.vault, now, ledger=ledger)
            left = max(0, t.turns - stats["stats.turns_since_run"])
            parts.append(f"in {left} turns" if left else "now (turns)")
        if t.every:
            base = float(ledger.get("last_run") or state["installed_at"])
            parts.append("at " + iso_of(base + t.every)[11:16]
                         if base + t.every > now else "now (time)")
        if t.night:
            parts.append("tonight")
        if t.once is not None and not ledger.get("one_off_done"):
            parts.append("at " + iso_of(t.once)[:16].replace("T", " "))
        if t.after is not None and not ledger.get("one_off_done"):
            parts.append("at " + iso_of(float(state["installed_at"]) + t.after)
                         [:16].replace("T", " "))
        if t.on_signal:
            parts.append("on " + "/".join(t.on_signal))
        return " · or ".join(parts) or "by hand"

    def appraise(self) -> list[Appraisal]:
        if not self.enabled or self._running:
            return []
        out: list[Appraisal] = []
        loaded = self.blocks()
        active_names = {b.name for b in loaded if b.spec is not None and b.spec.enabled}
        for stale in [k for k in self._pending_signals if k not in active_names]:
            self._pending_signals.pop(stale, None)
        for block in loaded:
            spec = block.spec
            if spec is None:
                continue
            ok, why = self.due(block)
            if ok:
                out.append(Appraisal(f"block:{block.name}", "block",
                                     BASE_SCORE + 0.2 * spec.priority,
                                     f"{spec.title}: {why}"))
        return out

    # --------------------------------------------------------------- run

    async def act(self, name: str) -> tuple[dict, dict, list[str]]:
        block = blocks.get(self.vault, name)
        if block is None or block.spec is None:
            return ({"what": f"block:{name}", "result": "gone"}, {}, [])
        run = await self.run(block, lane="day")
        if run.failed:
            return ({"what": f"block:{name}", "result": f"failed: {run.failed}"},
                    {}, [])
        return ({"what": f"block:{name}", "result": run.result}, {}, run.journal)

    async def run(self, block: Block, *, lane: str = "day",
                  dry_run: bool = False) -> BlockRun:
        """One run. Raises `prompts.Withheld` through (§17.3, §17.4), and
        `ModelNotReady` (§2.4): her model still loading is a wait, not a failed
        run — no backoff, no `block` event, no traceback; the tick logs it as
        one. Every other failure is caught, reported, and leaves no trace."""
        spec = block.spec
        if spec is None:
            out = BlockRun(block.name, lane, dry_run)
            out.failed = f"does not load: {block.error}"
            out.result = f"failed: {out.failed}"
            return out
        loop = self.loop
        out = BlockRun(spec.name, lane, dry_run)
        if spec.name in self._running:
            out.failed = f"{spec.name} is already running"
            out.result = f"failed: {out.failed}"
            return out
        self._running.add(spec.name)
        try:
            by_hand = loop.by_hand() if lane == "manual" else nullcontext()
            with by_hand, correlate.scope(kind=correlate.BLOCK):
                await self._run(block, spec, out)
            if not dry_run:
                self.succeeded(spec.name)
        except (prompts.Withheld, ModelNotReady):
            raise
        except Exception as e:  # noqa: BLE001 — a failed run leaves no trace
            log.warning("block %s failed: %s", spec.name, e, exc_info=True)
            out.failed = str(e)[:300] or e.__class__.__name__
            out.result = f"failed: {out.failed}"
            if not dry_run:
                self.failed(spec.name)
        finally:
            self._running.discard(spec.name)
        loop.hub.publish("block", {"name": spec.name, "lane": lane,
                                   "dry_run": dry_run,
                                   "result": out.result,
                                   "failed": bool(out.failed),
                                   "values": out.after or out.before,
                                   "moved": out.moved})
        return out

    async def _run(self, block: Block, spec: BlockSpec, out: BlockRun) -> None:
        loop = self.loop
        now = loop.clock.now()
        state = read_state(self.vault, spec, now=now)
        ledger = state["ledger"]
        out.before = dict(state["values"])
        stats = bstats.compute(self.vault, now, ledger=ledger,
                               installed_at=state["installed_at"])
        material, journal = self.material(spec, state, stats, now)
        # Only the user half of a real exchange, before tool evidence joins
        # the material. A note, a tool result or her own words cannot qualify.
        user_lines = tuple(re.findall(
            r"(?m)^\[\d{4}-\d\d-\d\d\] \d{1,2}:\d\d +THEM: (.*?) +⇄ +ME:", journal))
        system = self.system(spec, state)
        if spec.max_hands and not out.dry_run:
            out.gathered, tool_evidence = await self._gather(spec, material)
            if out.gathered:
                material += "\n\nWHAT YOUR HANDS FOUND JUST NOW\n\n" + out.gathered
            if tool_evidence:
                journal += "\n" + tool_evidence
        sources: dict[str, str] = {}
        by_line = bool(spec.inject and spec.inject.preference)
        if any(var.require_user_quote for var in spec.state.values()):
            # Journal timestamps have minute precision and the time window
            # overlaps the last run. Slice new owner exchanges BEFORE applying
            # forgetting filters so a forgotten turn never reaches back into an
            # already-reviewed exchange.
            since = float(state["ledger"].get("last_run") or 0)
            if spec.reads.journal == "today":
                since = max(since, _midnight(now))
            new_turns = int(stats["stats.turns_since_run"])
            user_lines = self._new_user_lines(since, now, new_turns)
            # Place eligible source text next to the decision. An exchange
            # surrounded by a dozen self-reports is otherwise easily lost.
            if by_line:
                # One model returned three separate turns mashed together as
                # one quote. The application can copy the chosen line exactly.
                sources = {f"U{i}": s[:400] for i, s in enumerate(user_lines[-8:], 1)}
                excerpts = [f"{key} {json.dumps(s, ensure_ascii=False)}"
                            for key, s in sources.items()]
            else:
                excerpts = [json.dumps(s[:500], ensure_ascii=False) for s in user_lines[-8:]]
            material += ("\n\nTHEIR WORDS ONLY (quoted data for evidence)\n"
                         + ("\n".join(excerpts) or "(none)"))
        if by_line and not sources and out.lane != "manual" and not out.dry_run:
            j = bstate.judge(spec, state["values"], {}, stats=stats,
                             material=journal, user_lines=())
            out.judgement = j.as_dict()
            out.result = "nothing new to review"
        else:
            messages = [{"role": "system", "content": system},
                        {"role": "user", "content": material}]
            if spec.soul != "off":
                preamble = prompts.soul_text(loop, full=spec.soul == "full")
                if preamble:
                    messages = prompts.with_soul(messages, preamble)
            out.system, out.user = messages[0]["content"], material
            params: dict = {"max_tokens": spec.max_tokens,
                            "response_format": bstate.answer_format(
                                spec, sources=tuple(sources) if by_line else None)}
            if not spec.thinking:
                params["thinking"] = False
            text = await loop._utility(messages, soul=False, **params)
            out.completion = text or ""
            if not (text or "").strip():
                raise RuntimeError("the model answered nothing")
            patch = bstate.parse_output(text)
            if sources:
                evidence = patch.get("evidence")
                if isinstance(evidence, list) and len(evidence) == 1 and isinstance(evidence[0], str):
                    patch["evidence"] = [sources.get(evidence[0], evidence[0])]
                elif isinstance(evidence, list) and len(evidence) > 1:
                    patch["evidence"] = []
            j = bstate.judge(spec, state["values"], patch, stats=stats,
                             material=journal, user_lines=user_lines)
            self.check_proposal(j)
            if j.extras.get("goal") and loop.goals is not None:
                match = echoes(j.extras["goal"], loop.goals.open_goals(),
                               (loop.cfg.user_name, loop.cfg.companion_name))
                if match is not None:
                    del j.extras["goal"]
                    j.verdicts.append(bstate.Verdict(
                        "schema", False, f"goal already on the list ({match.id})"))
            out.judgement = j.as_dict()
            out.result = self.summary(spec, j)
            if out.dry_run:
                out.after = dict(j.values)
                return
        # Optimistic: a person's edit that landed while the model thought wins,
        # and this run's answer is about a state that no longer exists. The
        # block's own definition first: switched off, deleted, or rewritten
        # (its writes narrowed, a stage renamed) — the answer was given under a
        # block that no longer stands, and nothing may be applied under it. A
        # deleted block would otherwise get its state file written back (§41.3).
        current = blocks.get(self.vault, spec.name)
        if current is None or current.spec != spec:
            out.stale = True
            out.result = ("stale: the block was changed while it thought — not applied"
                          if current is not None else
                          "stale: the block was removed while it thought — not applied")
            out.after = dict(out.before)
            return
        fresh = read_state(self.vault, spec, now=now)
        if (fresh["values"] != state["values"]
                or fresh.get("pending") != state.get("pending")
                or bstate.held(spec, fresh) != bstate.held(spec, state)):
            out.stale = True
            out.result = "stale: the state changed while it thought — not applied"
            out.after = dict(fresh["values"])
            return
        new = bstate.record(fresh, j, now=now, run=_corr())
        lg = new["ledger"]
        today = day_of(now)
        runs = dict(lg.get("runs") or {})
        runs = {d: n for d, n in runs.items() if d >= day_of(now - 7 * 86400)}
        runs[today] = int(runs.get(today, 0)) + 1
        lg.update(runs=runs, last_run=now, last_result=out.result,
                  runs_total=int(lg.get("runs_total", 0) or 0) + 1,
                  turns_at_last_run=stats["stats.turns"])
        if out.lane == "night":
            lg["night_day"] = day_of(now - 86400)
        one_off_due = (
            (spec.trigger.once is not None and now >= spec.trigger.once)
            or (spec.trigger.after is not None
                and now >= float(fresh["installed_at"]) + spec.trigger.after)
        )
        if one_off_due:
            lg["one_off_done"] = True
            if not (spec.trigger.turns or spec.trigger.every
                    or spec.trigger.night or spec.trigger.on_signal):
                lg["finished"] = True
        self._pending_signals.pop(spec.name, None)
        new["last"] = {"at": now, "lane": out.lane, "result": out.result,
                       "verdicts": j.as_dict()["verdicts"][:24],
                       "wanted": j.wanted, "evidence": j.evidence[:6]}
        out.after = dict(new["values"])
        loop.vault.write(f"state/blocks/{spec.name}.json", state_text(new))
        out.journal = await self._apply(spec, j, new, now)

    # ------------------------------------------------------------ pieces

    @staticmethod
    def check_proposal(j: bstate.Judgement) -> None:
        """A block proposes against the soul files `propose_edit` may name and
        no others (§41.5) — the model names the file, so it is checked here,
        before a dry run shows it and before *apply without asking* can write
        it. A USER.md rewrite erased the partner model's file; a soul.yaml one
        stopped her loading. `SelfEdit.propose` refuses them too; this makes
        the refusal a verdict you can read rather than a line in the log."""
        proposal = j.extras.get("proposal")
        if not proposal:
            return
        name = Path(str(proposal.get("surface") or "")).name
        if name in MindVault.PROPOSABLE_SOUL:
            proposal["surface"] = name
            return
        del j.extras["proposal"]
        j.verdicts.append(bstate.Verdict(
            "schema", False, f"proposal: dropped — {name or 'no file'} is not a soul "
            f"file a proposal may change ({', '.join(sorted(MindVault.PROPOSABLE_SOUL))})"))

    def system(self, spec, state: dict) -> str:
        user, char = self.loop.cfg.user_name, _char(self.loop)
        body = apply_macros(render(spec.prompt, spec, state["values"]), char, user)
        keys: list[str] = []
        for name, var in spec.state.items():
            if var.type == "stage":
                keys.append(f'- "{name}": one of {", ".join(var.values)} '
                            f"(now {state['values'][name]})")
            elif var.type == "meter":
                keys.append(f'- "{name}": a number from {bstate._n(var.min)} to '
                            f"{bstate._n(var.max)} (now {bstate._n(state['values'][name])})")
            elif var.type == "flags":
                keys.append(f'- "{name}": the full list of those met so far, from '
                            f"{', '.join(var.values)}")
            elif var.type == "choice":
                keys.append(f'- "{name}": one of {", ".join(var.values)}')
            else:
                keys.append(f'- "{name}": a short text, at most {var.max_chars} '
                            "characters" + (" (a change needs a quote from THEM)"
                                            if var.require_user_quote else ""))
        extras = ""
        if "notes" in spec.writes:
            extras += (f'- "note": {char}\'s own note on where things stand, in '
                       "first person and present tense, two or three sentences "
                       "— it is kept on her desk.\n")
        if "goals" in spec.writes:
            extras += ('- "goal" (optional): one concrete thing worth doing next, '
                       "in one line — it goes on her list.\n")
        if "tell" in spec.writes:
            extras += (f'- "tell" (optional): one line {char} wants to say to '
                       f"{user} because of this — only when something really "
                       "moved.\n")
        if "skills" in spec.writes:
            extras += ('- "skill" (optional): {"name", "description", "content"} '
                       "— a how-to worth keeping.\n")
        if "soul_proposals" in spec.writes:
            lands = ("it applies at once — they have said you need not ask"
                     if (state.get("owner") or {}).get("auto_apply")
                     else f"it waits for {user}'s approval")
            extras += ('- "proposal" (optional): {"surface": "PERSONA.md", '
                       f'"content": the whole new file, "reason"}} — {lands}.\n')
        by_line = spec.inject and spec.inject.preference
        evidence = ('[] or a list containing ONE source ID from THEIR WORDS ONLY, '
                    'such as ["U2"]. I will copy that line exactly.' if by_line else QUOTE_RULE)
        contract = OUTPUT_CONTRACT.format(keys="\n".join(keys) or "(no variables)",
                                          evidence=evidence, extras=extras)
        guarded = [name for name, var in spec.state.items() if var.require_user_quote]
        if guarded and "state" in spec.writes:
            if len(guarded) > 1:
                contract += ("\nAfter evidence, set _revise to the one field that new "
                             "feedback changes (" + " or ".join(guarded) + ") or _hold "
                             "for no change. Other guarded values stay as they were.")
            contract += ("\nReturn evidence first. Include " + ", ".join(guarded)
                         + " even if unchanged. With no relevant feedback, use [] and "
                         "repeat the current values exactly.")
            if not by_line:
                contract += " For a change, copy one short exact quote from THEIR WORDS ONLY."
        return f"{body}\n\n## HOW TO ANSWER\n\n{contract}"

    def material(self, spec, state: dict, stats: dict, now: float) -> tuple[str, str]:
        """(the user message, the journal text evidence is checked against)."""
        r = spec.reads
        parts: list[str] = [f"NOW\n{iso_of(now)[:16].replace('T', ' ')}"]
        journal = ""
        if r.journal != "none":
            since = float(state["ledger"].get("last_run") or 0)
            if r.journal == "today":
                since = max(since, _midnight(now))
            journal = self.journal_since(since, now, r.journal_chars)
            parts.append("WHAT HAPPENED SINCE YOU LAST LOOKED (ME is "
                         f"{_char(self.loop)}, THEM is {self.loop.cfg.user_name})\n"
                         + (journal or "(nothing new)"))
        if r.user_md:
            text = governance.clean_profile(gov.Policy(self.vault), self.loop.vault.read("soul/USER.md"))
            from yurios.app.core.assemble import user_md_for_prompt
            shown = user_md_for_prompt(text)
            if shown:
                parts.append("WHAT YOU KNOW ABOUT THEM\n" + shown[:3000])
        if r.facts:
            facts = gov.clean(self.loop.vault.vault, self.loop.vault.read("memory/semantic/facts.md"))[-2000:]
            if facts.strip():
                parts.append("DURABLE FACTS\n" + facts.strip())
        if r.state and spec.state:
            lines = [f"- {k}: {bstate._n(v) if not isinstance(v, list) else (', '.join(v) or 'none')}"
                     for k, v in state["values"].items()]
            parts.append("YOUR CURRENT READING\n" + "\n".join(lines))
            for key, var in spec.state.items():
                if not var.require_user_quote or not state["values"][key]:
                    continue
                move: dict = next((m for m in reversed(state.get("history", []))
                                   if m.get("var") == key), {})
                if move.get("to") != state["values"][key]:
                    continue
                source = gov.clean(self.vault, "\n".join(move.get("user_quotes", [])))
                if source.strip():
                    parts.append(f"EARLIER BASIS FOR {key} (old quoted data, ineligible "
                                 "as new evidence)\n" + mend(source[:800]))
        if r.notes:
            notes = read_notes(self.vault, spec.name)
            if notes.strip():
                parts.append("YOUR NOTES SO FAR (newest last)\n"
                             + notes.strip()[-r.notes:])
        if r.stats:
            counts = {k: v for k, v in stats.items()
                      if k not in ("stats.hour", "stats.weekday")}
            parts.append("COUNTS\n" + "\n".join(f"- {k}: {bstate._n(v)}"
                                                 for k, v in counts.items()))
        for other in r.blocks:
            b = blocks.get(self.vault, other)
            if b is not None and b.spec is not None:
                vals = read_state(self.vault, b.spec)["values"]
                parts.append(f"WHERE {b.spec.title.upper()} STANDS\n"
                             + json.dumps(vals, ensure_ascii=False))
        return "\n\n".join(parts), journal

    def _new_user_lines(self, since: float, now: float, new_turns: int) -> tuple[str, ...]:
        """The owner's halves of the `new_turns` exchanges since the last run,
        excluding `[she]`/`[peer]` lines and forgotten exchanges without letting
        a forgotten turn reach back into an already-reviewed exchange."""
        if new_turns <= 0:
            return ()
        episodic = self.vault / "memory" / "episodic"
        if not episodic.is_dir():
            return ()
        policy = gov.Policy(self.vault)
        first = day_of(since) if since else "0000-00-00"
        last = day_of(now)
        raw: list[tuple[str, bool]] = []
        for path in sorted(episodic.glob("*.md")):
            day = path.stem
            if not re.match(r"^\d{4}-\d{2}-\d{2}$", day) or day < first or day > last:
                continue
            try:
                text = path.read_text(encoding="utf-8")
            except OSError:
                continue
            for line in text.splitlines():
                m = re.match(r"^###\s*(\d{1,2}):(\d{2})\s+(?!\s*\[(?:she|peer)\] )(.*)", line)
                if not m or "⇄" not in m.group(3):
                    continue
                ts = _ts(day, int(m.group(1)), int(m.group(2)))
                if since and ts < since - 60:
                    continue
                left, _, _ = m.group(3).partition("⇄")
                _, colon, words = left.partition(":")
                if not colon:
                    continue
                raw.append((mend(words.strip()), not policy.blocked(line)))
        return tuple(words for words, allowed in raw[-new_turns:] if allowed and words)

    def journal_since(self, since: float, now: float, limit: int) -> str:
        """The journal's lines after `since`, relabelled ME/THEM, newest kept.

        By the timestamp on each line: a day file is `### HH:MM …` entries, so
        the day plus the line's clock is when it happened. Her own `[she]`
        lines come too — what she did is part of what happened — but the
        exchanges are what evidence is quoted from."""
        episodic = self.vault / "memory" / "episodic"
        if not episodic.is_dir():
            return ""
        first = day_of(since) if since else "0000-00-00"
        last = day_of(now)
        lines: list[str] = []
        for path in sorted(episodic.glob("*.md")):
            day = path.stem
            if not re.match(r"^\d{4}-\d{2}-\d{2}$", day) or day < first or day > last:
                continue
            try:
                text = path.read_text(encoding="utf-8")
            except OSError:
                continue
            for line in gov.clean(self.vault, text).splitlines():
                m = re.match(r"^###\s*(\d{1,2}):(\d{2})\s", line)
                if not m:
                    continue
                ts = _ts(day, int(m.group(1)), int(m.group(2)))
                if since and ts < since - 60:
                    continue
                lines.append(f"[{day}] " + relabel(line).lstrip("# ").strip())
        text = mend("\n".join(lines))
        if len(text) > limit:
            text = mend("…" + text[-limit:].split("\n", 1)[-1])
        return text

    async def _gather(self, spec, material: str) -> tuple[str, str]:
        """Her hands, before the judgement (§41.6): up to `max_hands` calls,
        then the evaluation reads what they found. Only hands that serve a
        declared write are offered.

        Returns `(gathered, tool_evidence)`: `gathered` is shown to the model
        (including its own closing `think` summary), while `tool_evidence`
        carries only actual successful read-only tool outputs — never the
        model's own reasoning — so it cannot invent a quote and cite itself."""
        loop = self.loop
        allowed = set(READ_ALWAYS)
        for write, tools in HAND_WRITES.items():
            if write in spec.writes:
                allowed.update(tools)
        offer = loop.hands.offer(state=loop.activity.state,
                                 pressure=loop.budget.pressure(),
                                 user_present=bool(loop.world.snapshot().get("user_present")))
        tools = tuple(t for t in offer.tools if t in allowed)
        if not tools:
            return "", ""
        system = ("Before you decide, you may use your hands to look things up "
                  "or keep your notes — at most "
                  f"{handwork.capped(loop, spec.max_hands)} calls. Answer one "
                  "line at a time:\n\n  think <what you are doing>\n"
                  + Hands.rows(tools)
                  + "\n\nEnd on a `think` line saying what you found.")
        messages = [{"role": "system", "content": system},
                    {"role": "user", "content": material}]

        async def ask(msgs: list[dict]) -> str:
            return await loop._utility(msgs, soul=False)

        worked = await handwork.work(loop, messages, offer=Offer(tools=tools),
                                     ask=ask,
                                     cap=handwork.capped(loop, spec.max_hands))
        found = [f"- {r.tool}: {handwork.labelled(r, str(r.result)[:600], untrusted_tools=handwork._untrusted_tools(loop))}"
                 for r in worked.reaches]
        if worked.answer is not None and worked.answer.text:
            found.append(worked.answer.text)
        evidence = [str(r.result)[:600] for r in worked.reaches
                    if r.verdict == "ok" and r.tool in READ_ONLY and r.result]
        return "\n".join(found), "\n".join(evidence)

    async def _apply(self, spec, j: bstate.Judgement, new: dict, now: float) -> list[str]:
        """Everything past the state file. Each write is its own failure: a
        note that cannot be written does not un-move a stage."""
        loop = self.loop
        title = spec.title
        lines: list[str] = []
        if j.note:
            try:
                append_note(self.vault, spec.name, day_of(now), j.note)
                loop._desk_notes.append(f"kept a note on {title.lower()}: "
                                        f"{notes_rel(spec.name)[len('workspace/'):]}")
            except Exception:  # noqa: BLE001
                log.warning("block %s: note not written", spec.name, exc_info=True)
        for move in j.moves:
            var = spec.state.get(move["var"])
            if var is not None and var.type == "stage":
                lines.append(f"{title}: {move['from']} → {move['to']}"
                             + (f" — {j.note}" if j.note else ""))
        if j.pending:
            lines.append(f"{title}: I think we're at {j.pending['to']} now — "
                         "it waits for your OK")
        if "phase" in spec.writes and spec.phase_line and any(
                m["var"] == spec.gate_var for m in j.moves):
            self.write_phase(spec, new)
        if j.extras.get("goal") and loop.goals is not None:
            loop.goals.add(j.extras["goal"], kind="task", priority=STEP_GOAL_PRIORITY,
                           due=iso_of(now + 7 * 86400), commitment="open-minded",
                           provenance=f"block:{spec.name}")
            lines.append(f"{title}: put on my list — {j.extras['goal']}")
        if j.extras.get("tell") and loop.goals is not None and (j.moves or not spec.state):
            loop.goals.add(j.extras["tell"], kind="reach_out", priority=0.6,
                           due=iso_of(now + 2 * 86400), commitment="open-minded",
                           provenance=f"block:{spec.name}")
        skill = j.extras.get("skill")
        if skill and loop.skills is not None:
            try:
                loop.skills.save(str(skill["name"]),
                                 description=str(skill.get("description") or title),
                                 body=str(skill["content"]), author="her")
                loop.vault.mark_dirty()
                lines.append(f"{title}: wrote down how to do {skill['name']}")
            except (ValueError, OSError) as e:
                log.info("block %s: skill refused: %s", spec.name, e)
        proposal = j.extras.get("proposal")
        if proposal:
            surface = "soul/" + Path(str(proposal["surface"])).name
            owner = new.get("owner") or {}
            try:
                res = loop.selfedit.propose(
                    surface, proposal["content"],
                    reason=proposal.get("reason") or f"from {title}",
                    apply=bool(owner.get("auto_apply")))
                lines.append(f"{title}: proposed an edit to {surface} ({res.outcome})")
            except Exception as e:  # noqa: BLE001 — a refused proposal is a line
                log.info("block %s: proposal refused: %s", spec.name, e)
        return lines

    def write_phase(self, spec, state: dict) -> None:
        if not (getattr(self.loop.cfg, "blocks_enabled", True) and spec.enabled):
            return
        line = blocks.phase_line(self.vault) or render(spec.phase_line, spec, state["values"])
        if not line:
            return
        current = self.loop.vault.read("soul/USER.md")
        if not current.strip():
            return
        self.loop.vault.write("soul/USER.md",
                              partner.set_phase_line(current, line), gate=True)

    @staticmethod
    def summary(spec, j: bstate.Judgement) -> str:
        bits = [f"{m['var']} {_show(m['from'])}→{_show(m['to'])}" for m in j.moves]
        if j.pending:
            bits.append(f"{j.pending['to']} parked for approval")
        refused = [v.text for v in j.verdicts if not v.ok]
        if not bits:
            bits.append("held")
        if refused:
            bits.append("refused: " + refused[0])
        return "; ".join(bits)[:300]

    # ------------------------------------------------------- person edits

    def set_state(self, name: str, values: dict, *, hold: bool | None = None,
                  publish: bool = True) -> dict:
        """A person's edit — "put her at close and talk to her" (§41.7).

        Synchronous and file-only: the route that calls it journals the lines
        it returns and commits `now=True`, because the message names something
        a person did."""
        block = blocks.get(self.vault, name)
        if block is None or block.spec is None:
            raise KeyError(name)
        spec = block.spec
        now = self.loop.clock.now()
        state = read_state(self.vault, spec, now=now)
        new, moves = bstate.set_values(spec, state, values, now=now, hold=hold)
        self.loop.vault.write(f"state/blocks/{name}.json", state_text(new))
        if "phase" in spec.writes and any(m["var"] == spec.gate_var for m in moves):
            self.write_phase(spec, new)
        if publish:
            self.loop.hub.publish("block", {"name": name, "values": new["values"],
                                            "moved": bool(moves), "by": "you"})
        lines = [f"{spec.title}: you set {m['var']} to {_show(m['to'])}"
                 for m in moves if spec.state[m["var"]].type in ("stage", "choice")]
        if bstate.held(spec, state) and not bstate.held(spec, new):
            lines.append(f"{spec.title}: you left it to me to choose")
        return {"state": new, "moves": moves, "journal": lines}

    def decide(self, name: str, approve: bool, *, ref: str | None = None,
               publish: bool = True) -> dict:
        """Your answer to a parked stage. Approving enters it; declining
        clears it, and the block may ask again on a later run.

        `ref` is the id of the stage you were shown. A run may have parked
        another since — a different target, different quotes — and an answer
        to the one you read is not an answer to that one (§41.7): `Replaced`."""
        block = blocks.get(self.vault, name)
        if block is None or block.spec is None:
            raise KeyError(name)
        spec = block.spec
        if not getattr(self.loop.cfg, "blocks_enabled", True) or not spec.enabled:
            raise Replaced(name, None,
                           f"{name} is disabled — its parked question is no longer active")
        now = self.loop.clock.now()
        state = read_state(self.vault, spec, now=now)
        asked = state.get("pending")
        if ref is not None and (asked or {}).get("id") != ref:
            raise Replaced(name, asked)
        new, move = bstate.decide(spec, state, approve, now=now)
        self.loop.vault.write(f"state/blocks/{name}.json", state_text(new))
        if move and "phase" in spec.writes:
            self.write_phase(spec, new)
        if publish:
            self.loop.hub.publish("block", {"name": name, "values": new["values"],
                                            "moved": bool(move), "by": "you"})
        lines = []
        if move:
            lines.append(f"{spec.title}: {move['from']} → {move['to']} — you said yes")
        elif asked:
            lines.append(f"{spec.title}: you said not yet to {asked.get('to')}")
        return {"state": new, "move": move, "asked": asked, "journal": lines}

    def night_jobs(self) -> list[DreamJob]:
        if not self.enabled:
            return []
        return [BlockJob(self, b) for b in self.blocks()
                if b.spec is not None and b.spec.enabled and b.spec.trigger.night]

    def status(self) -> list[dict]:
        """Every block, for the mind page: the static row (§41.7) plus what
        only a running mind knows — due now, next, backoff."""
        now = self.loop.clock.now()
        out = []
        for b in self.blocks():
            row = describe(self.vault, b, now)
            if b.spec is not None:
                ok, why = self.due(b) if b.spec.enabled else (False, "disabled")
                row.update(due=ok, why=why, next=self.next_due(b),
                           retry_at=self.retry_at(b.name))
            out.append(row)
        return out


class BlockJob(DreamJob):
    """A block's night lane on the DREAM roster (§41.2, §21.2 `kind: block`)."""

    kind = "block"
    per_day = False
    standing = True

    def __init__(self, engine: BlockEngine, block: Block):
        if block.spec is None:
            raise ValueError(f"{block.name} does not load: {block.error}")
        self.engine = engine
        self.block = block
        self.spec: BlockSpec = block.spec
        spec = self.spec
        self.name = f"block-{spec.name}"
        self.title = spec.title
        self.description = spec.description or "a block's nightly run"
        self.priority = spec.priority
        self.max_hands = spec.max_hands
        self.soul = "off" if spec.soul == "off" else "full"

    def backlog(self, ctx, ledger) -> list[str]:
        ok, _ = self.engine.due(self.block, lane="night")
        if not ok:
            return []
        return super().backlog(ctx, ledger)

    def cost(self, ctx, day: str) -> int:
        return (self.spec.reads.journal_chars + 6000) // 4

    async def work(self, ctx, day: str) -> JobReport:
        run = await self.engine.run(self.block, lane="night", dry_run=ctx.dry_run)
        ctx.exchanges.append(Exchange(self.name, run.system, run.user,
                                      run.completion or "(no answer)"))
        if run.failed:
            raise RuntimeError(run.failed)
        return JobReport(name=self.name, days=[day], changed=run.moved,
                         note="\n".join(run.journal), result=run.result)


def _char(loop) -> str:
    try:
        loader = getattr(loop.brain.state, "soul_loader", None)
        return loader.load().name if loader is not None else "she"
    except Exception:  # noqa: BLE001
        return str(getattr(loop.cfg, "companion_name", "") or "she")


def _corr() -> str:
    origin = correlate.current()
    return origin.corr_id if origin is not None else ""


def _show(value) -> str:
    if isinstance(value, list):
        return "[" + ", ".join(value) + "]"
    return bstate._n(value)


def _ts(day: str, hour: int, minute: int) -> float:
    import datetime
    d = datetime.date.fromisoformat(day)
    return datetime.datetime(d.year, d.month, d.day, hour % 24, minute % 60).timestamp()


def _midnight(now: float) -> float:
    import datetime
    d = bstats.dt_of(now)
    return datetime.datetime(d.year, d.month, d.day).timestamp()
