"""REGULATE's daily duties — the housekeeping a tick does between decisions.

Not the decisions themselves: this is the bookkeeping that has to happen
*around* them. The engine cursor written after the commit rather than before it
(§15.1), the local-midnight rollover that closes yesterday's day file and files
the leftovers, the maintenance goals that fall out of what the Vault looks like
this morning, and the bootstrap handoff that runs once and then never again.

Split out of `loop.py` because these are read for a different reason than a
tick is: when something did not happen overnight, or happened twice. `loop`
keeps `_persist` as a method because the tick body calls it at a precise point
in its own sequence, and that ordering is the whole of what it is for.

`loop` is unannotated for the reason `world/runtime.py` gives: naming its type
means importing `MindLoop`, and `tests/test_layering.py` reads a
`TYPE_CHECKING` import off the parse tree like any other.
"""
from __future__ import annotations

import logging

from yurios.app.memory import partner

from . import acts, goalwork
from .goals import CHECK_IN
from .policy import awake, quiet_hour, quiet_window
from .selfedit import SoulShapeError
from .util import day_of, iso_of, ts_of_iso
from .vaultio import ConstitutionReadOnly

log = logging.getLogger("mind.housekeeping")


def day_rollover(loop, now: float) -> list[str]:
    """Once per local day: apply commitment strategies, roll the hands'
    caps, and file what has been left standing (SPEC §22.2, §26).

    `reconsider()` used to run on `suspend_gap` alone — i.e. only after the
    machine had slept two hours — so a goal that went stale while she was
    awake was defended forever by a strategy nobody ever asked. Cheap and
    idempotent, which is why once a day is enough and more would be noise.
    """
    today = day_of(now)
    if loop.reconsidered_on == today:
        return []
    loop.reconsidered_on = today
    loop.hands.roll()
    dropped = loop.goals.reconsider()
    notes = [f"let go of: {g.text} (the moment for it passed)" for g in dropped]
    # …except for whatever they were holding for you (§18.2a).
    notes += goalwork.rescue_pictures(loop, dropped)
    return notes + loop._file_maintenance()


def _note(delta: partner.PersonaDelta) -> str:
    """The journal gets the gist, not the whole approval sentence — the
    stakes clause is for the panel, where there is a button to press."""
    return delta.reason.split(". ", 1)[0]


def propose_learned_persona(loop) -> list[str]:
    """Queue a PERSONA.md edit when USER.md learned how they asked her to be.

    USER.md is the runtime's to write (§2.1). PERSONA.md is gated (§23): a
    preference like "Yandere-lite" sitting in the partner model forever is
    how design-for-evolution stayed aspirational. The door is the same
    self-edit queue every other identity write uses — she proposes, you
    approve, git log records it.
    """
    data = partner.read_persona_delta(loop.cfg.vault_dir)
    if not data or data.get("queued"):
        return []
    if data.get("edit_id"):
        loop.selfedit.withdraw(data["edit_id"])
    elif data.get("superseded_reason"):
        for edit in loop.selfedit.pending():
            if (edit["surface"] == "soul/PERSONA.md"
                    and edit["reason"] == data["superseded_reason"]):
                loop.selfedit.withdraw(edit["id"])
    lines = [str(x).strip() for x in data.get("lines") or [] if str(x).strip()]
    if not lines:
        return []
    # What lands in PERSONA.md is each direction said of her, which DREAM
    # writes (one utility call a night). A line learned today and not restated
    # yet waits for tonight: the raw bullet is a note about the user, and in
    # her prompt backbone it read as one.
    restated = partner.restated_lines(data)
    if any(line not in restated for line in lines):
        return []
    delta = partner.PersonaDelta(
        lines=[restated[line] for line in lines],
        phase=str(data.get("phase") or "mid"),
        reason=str(data.get("reason")
                   or partner.persona_reason(lines)),
    )
    try:
        persona = loop.vault.read("soul/PERSONA.md")
    except FileNotFoundError:
        return []
    if partner.learned_already_in_persona(persona, delta):
        partner.mark_persona_delta_queued(loop.cfg.vault_dir)
        return []
    try:
        new = partner.apply_learned_to_persona(persona, delta)
    except Exception:
        log.exception("persona delta could not be applied to PERSONA.md")
        return []
    try:
        result = loop.selfedit.propose(
            "soul/PERSONA.md", new, reason=delta.reason)
    except (SoulShapeError, ConstitutionReadOnly, PermissionError) as exc:
        log.warning("persona delta refused at the door: %s", exc)
        return []
    if result.outcome == "queued":
        partner.mark_persona_delta_queued(loop.cfg.vault_dir, result.id)
        return [f"queued a persona edit: {_note(delta)}"]
    if result.outcome == "applied":
        partner.mark_persona_delta_queued(loop.cfg.vault_dir)
        return [f"persona learned: {_note(delta)}"]
    return []


def leftover(loop, which: str) -> bool:
    if which == "shelf":
        return bool(loop.knowledge.pending_docs())
    return bool(loop.cfg.dream_enabled and loop.cfg.utility_enabled
                and loop.dreams.backlog())


def close_cleared_maintenance(loop, which: str) -> list[str]:
    """The close half of `file_maintenance` (SPEC §22.5): a goal standing for
    a leftover closes when the leftover clears — not only at the one morning
    a day later.

    The rollover's pass can never do it alone for DREAM: it runs at local
    midnight, the exact tick yesterday's journal becomes new backlog, so
    under normal operation the leftover is back before the reconciler ever
    looks. The close therefore also runs from the act that actually clears
    the leftover — the direct DREAM impulse, which outranks the standing
    goal by design (`loop.MAINTENANCE`), and a night run by hand
    (`dream_now`). Without those call sites the goal sat `pending` for a
    month in a live vault while every night succeeded.
    """
    if leftover(loop, which):
        return []
    notes: list[str] = []
    for g in loop.goals.open_goals():
        if g.meta.get("auto") != which:
            continue
        loop.goals.set_state(g.id, "done")
        notes.append(f"cleared: {g.text}")
    return notes


def file_maintenance(loop) -> list[str]:
    """Standing leftovers become goals; cleared ones close themselves.

    Ingest and DREAM stay impulses — that is the cheap path and it is
    right. What was missing is that a shelf nobody got round to for three
    days is a *commitment*, and the goals page is where commitments are
    visible. Documented in `goals.py` as `maintenance:*` since the store was
    written, and never created until now.
    """
    notes: list[str] = []
    # Keyed on `meta.auto`, which only this method ever writes — NOT on the
    # provenance, which a person or a dream job may reasonably reuse. A
    # reconciler that closed every goal wearing a familiar label would close
    # work she filed herself, which is the opposite of a maintenance sweep.
    open_now = {g.meta.get("auto"): g for g in loop.goals.open_goals()
                if g.meta.get("auto")}
    for which, provenance, text, due_hours in loop.MAINTENANCE:
        existing = open_now.get(which)
        if loop._leftover(which):
            if existing is not None:
                continue
            loop.goals.add(
                text, kind="maintenance", priority=0.4,
                due=(iso_of(loop.clock.now() + due_hours * 3600)
                     if due_hours else None),
                # `single-minded`, not `open-minded`, and the due time is
                # why: `reconsider()` abandons an open-minded goal the
                # moment it goes stale, which for a due-dated one is the
                # very tick it becomes worth doing. A leftover drops when it
                # is moot, and the reconciler above is what decides that —
                # the shelf is empty, so the goal closes `done`.
                commitment="single-minded", provenance=provenance,
                meta={"auto": which})
            notes.append(f"put it on my own list: {text}")
        elif existing is not None:
            notes += close_cleared_maintenance(loop, which)
    return notes


def bootstrap_handoff(loop, now: float) -> list[str]:
    """The first session's handoff, once (SPEC §9.8, `soul-src/BOOTSTRAP.md`).

    The bootstrap file names three things the runtime should be left holding
    when it retires: a seeded `USER.md`, a first `MEMORY.md` line, and one
    standing `reach_out` in `goals.md`. The first two are the post-turn
    pipeline's, and it already does them (`app/memory/partner.py`,
    `store.remember`). The third was prose and nothing else — so the very
    first thing she ever learned about you produced no intention at all.

    Detected here rather than pushed from the retirement site because
    retirement happens in three places across two servers, none of which can
    reach a GoalStore without the app layer importing the mind layer. File
    presence is the flag, exactly as it is for the greeting; the date is
    persisted so this is a one-shot, not a thing that re-files whenever the
    goal is completed.
    """
    if loop.bootstrapped_on:
        return []
    soul = loop.cfg.vault_dir / "soul"
    if (soul / "BOOTSTRAP.md").is_file():
        return []                          # she has not met you yet
    if not (soul / "onboarded" / "BOOTSTRAP.done.md").is_file():
        # No bootstrap was ever installed (an imported card, a hand-built
        # vault). Nothing to hand off, and nothing to keep checking for.
        loop.bootstrapped_on = day_of(now)
        return []
    loop.bootstrapped_on = day_of(now)
    user_model = loop.vault.read("soul/USER.md")
    ongoing = ""
    in_ongoing = False
    for line in user_model.splitlines():
        if line.strip().lower() == "## ongoing":
            in_ongoing = True
            continue
        if in_ongoing and line.startswith("## "):
            break
        if in_ongoing and line.lstrip().startswith("-"):
            candidate = line.lstrip()[1:].strip()
            if candidate and not candidate.startswith("_("):
                ongoing = candidate
                break
    if not ongoing:
        return ["our first conversation is done; no concrete follow-up was left open"]
    goal = loop.goals.add(
        f"ask {loop.cfg.user_name} about this ongoing thread: {ongoing}",
        kind="reach_out", priority=0.55,
        due=iso_of(now + 36 * 3600), commitment="open-minded",
        provenance="bootstrap:first-session", meta={"about": ongoing})
    return [f"our first conversation is done; I want to follow it up: {goal.text}"]


def _heard(loop) -> tuple[float, float]:
    """When they last wrote to her, and when either of them last did. 0.0 is never."""
    world = loop.world.snapshot()

    def at(key: str) -> float:
        try:
            return ts_of_iso(str(world[key]))
        except (KeyError, TypeError, ValueError):
            return 0.0
    theirs = at("last_user_message")
    return theirs, max(theirs, at("last_contact_out"))


def _unanswered(loop, theirs: float) -> int:
    # Each new goal replaces the previous one. Keep its count even when a
    # queued successor was abandoned (e.g. after a live change of the cap).
    mine = [g for g in loop.goals.all() if g.provenance == CHECK_IN
            and ts_of_iso(g.created) > theirs]
    if not mine:
        return 0
    last = mine[-1]
    return int(last.meta.get("unanswered", 0)) + int(last.state == "done")


def check_in_at(loop) -> float | None:
    """When the silence is long enough to write into (SPEC §18.2d), or None."""
    every = float(getattr(loop.cfg, "mind_check_in_s", 0) or 0)
    theirs, last = _heard(loop)
    if every <= 0 or not theirs:
        return None
    limit = getattr(loop.cfg, "mind_check_in_limit", 0)
    if limit and (acts.contact_limit_reached(loop) or _unanswered(loop, theirs) >= limit):
        return None
    return last + every


def _span(seconds: float) -> str:
    for size, word in ((86400, "day"), (3600, "hour"), (60, "minute")):
        if seconds >= size:
            n = int(seconds // size)
            return f"{n} {word}{'' if n == 1 else 's'}"
    return "a moment"


def check_in(loop, now: float) -> None:
    """File the reach-out that is only about missing them (SPEC §18.2d).

    The other reach-outs come from having something to say, so looser gates
    alone never made her write into a silence: with an empty list there was
    nothing for them to let through. Files at most one, and only where Gate 2
    could send it now — a stack of them parked for morning would be one feeling
    said several times. Clock and counters only, no model (§15.1).
    """
    at = check_in_at(loop)
    theirs, _last = _heard(loop)
    mine = [g for g in loop.goals.all() if g.provenance == CHECK_IN]
    waiting = [g for g in mine if g.state in ("pending", "active", "waiting")]
    if waiting:
        # Answered, or switched off, before it went: there is nothing to say.
        if at is None or theirs > ts_of_iso(waiting[-1].created):
            for goal in waiting:
                loop.goals.set_state(goal.id, "abandoned")
        return
    if at is None or now < at or loop._engaged_now() or loop.budget.spent():
        return
    if loop.store.style.policy(now)["interruptions"] == "quiet":
        return                               # they asked her to be (§43.2)
    if (quiet_hour(now, quiet_window(loop.cfg))
            and not awake(loop.world.snapshot().get("last_user_message"), now)):
        return
    spent = loop.interrupts.get("count", 0) if loop.interrupts.get("date") == day_of(now) else 0
    if spent >= loop.cfg.mind_max_interrupts_per_day:
        return
    unanswered = _unanswered(loop, theirs)
    user = loop.cfg.user_name
    text = f"missing {user}: nothing from them for {_span(now - theirs)}"
    if unanswered:
        text += (f", and {unanswered} message{'' if unanswered == 1 else 's'} like "
                 "this already sent with no answer")
    loop.goals.drop_closed(CHECK_IN)
    # `prepared`: there is nothing to get ready, so no step with her hands first.
    loop.goals.add(text, kind="reach_out", priority=1.0, commitment="single-minded",
                   provenance=CHECK_IN,
                   meta={"prepared": iso_of(now), "unanswered": unanswered})
