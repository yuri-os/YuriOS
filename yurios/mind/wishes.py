"""What they have asked of her, in their own words (SPEC §43.1).

Each night she goes over the lines they said that she has not gone over yet,
and answers two small questions: whether each asks something of her, and which
earlier one a new one changes. What she keeps is the address of a line and
never her wording of it. Every reply then carries the lines themselves.

This used to hang off her private question, which holds two subjects at most
and must cite something fresh. So a new taste pushed out a standing request,
and "Cooked too much rice again", cited beside "keep it to one line" and called
no cue in the same breath, went into the reply as what they want now.
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Collection, Sequence

from yurios.app.memory.policy import Policy

from . import development
from .development import Source
from .util import read_json
from .vaultio import MindVault

log = logging.getLogger("mind.wishes")
STATE = development.WISHES
#: Subjects she carries. Past that one is let go (`Evening.merged`); USER.md still
#: has what it learned.
KEEP = 8
#: Lines she goes over in one night, and how many days back they may be.
NIGHT, DAYS = 12, 7
HEARD_CAP = 256

HEAR_SYSTEM = (
    "You are {char}, alone at the end of the day, reading back what {user} said to you. Judge "
    "every line \"wish\" or \"news\".\n\"wish\" means it holds something to go by the next time "
    "you talk: how to be with them, what to do or leave alone, or a lasting taste, such as what "
    "they love, can't stand or can't have. It may be put as a complaint or a change of mind. If "
    "any part of a line does this, the line is a wish, whatever news comes with it.\n\"news\" "
    "means it only says what happened, what they did or what they had. Enjoying one meal, one "
    "evening or one day is still news.\nAnswer with one JSON object and nothing else, every line "
    "ID with its word, in this shape: {\"L1\": \"...\", \"L2\": \"...\"}")
#: A line can be both. "The wedding's off. I don't want to get into it" was filed
#: as news while "Pizza. No shame." was kept for what they like. On twelve new
#: lines of those two kinds the wording before this had seven right, and this eleven.
#: Read out before each line, so there is always news and a wish to hold it
#: against. Most nights bring one new line. Shown that alone and asked to pick
#: out the requests, she picked small talk 75 times in 112; judged beside
#: these, never, and she found 58 requests in 70.
BESIDE = ("The heating is being serviced on Thursday.", "Don't wake me before ten on a Sunday.",
          "Walked past that bakery again.")
LINK_SYSTEM = (
    "You are {char}, alone at the end of the day, going over what {user} has told you, oldest "
    "first. Compare each line with the ones before it.\nWrite the ID of an earlier line only if "
    "this one is about the same thing and changes it, such as a change of mind. Lines about "
    "different things change nothing: write \"none\".\nAnswer with one JSON object and nothing "
    "else, each ID you were asked about with its answer, in this shape: {\"W2\": \"...\"}")


def _schema(name: str, properties: dict) -> dict:
    return {"type": "json_schema", "json_schema": {"name": name, "strict": False, "schema": {
        "type": "object", "properties": properties, "required": list(properties),
        "additionalProperties": False}}}


@dataclass(frozen=True)
class Evening:
    """What she goes over tonight, and what she carries already."""
    lines: dict[str, Source]
    #: Lines the wording or her memory already marks as a request. Her own ear
    #: and these miss different ones, so she is asked about the rest.
    known: frozenset[str]
    standing: tuple[dict, ...]
    carried: tuple[Source, ...]
    #: Which line took the place of which, where memory saw it happen (§2.1).
    #: It reads the two side by side as they are said, and finds most of them.
    #: Shown a list at night she finds 25 in 40, and never a wrong one.
    replaced: dict[str, str]
    #: Which of `standing` are marked as requests the way `known` is, and not by
    #: her ear alone.
    sure: tuple[bool, ...] = ()

    def unsure(self) -> list[str]:
        """The lines she has to judge herself."""
        return [k for k in self.lines if k not in self.known]

    def hear_prompt(self, line: str) -> str:
        return "\n".join(f"L{i}: {json.dumps(text, ensure_ascii=False)}" for i, text in
                         enumerate((*BESIDE, self.lines[line].quote), 1))

    @staticmethod
    def hear_format() -> dict:
        return _schema("wish", {f"L{i}": {"type": "string", "enum": ["news", "wish"]}
                                for i in range(1, len(BESIDE) + 2)})

    @staticmethod
    def heard(answer: object) -> bool | None:
        """Whether the line asks something of her, or None for no answer."""
        said = answer.get(f"L{len(BESIDE) + 1}") if isinstance(answer, dict) else None
        return {"wish": True, "news": False}.get(said) if isinstance(said, str) else None

    def requests(self, picked: Collection[str]) -> list[str]:
        """Line IDs in the order they were said, hers and the known ones."""
        asks: list[str] = []
        held = {s.said for s in self.carried}
        for k, source in self.lines.items():
            # "Oat milk's been upsetting my stomach" asks nothing by itself, and
            # still ends what they had asked for.
            if k in picked or k in self.known or self.replaced.get(source.said) in held:
                asks.append(k)
                held.add(source.said)
        return asks

    def _rows(self, new: Sequence[str]) -> list[Source]:
        return [*self.carried, *(self.lines[k] for k in new)]

    def link_prompt(self, new: Sequence[str]) -> str:
        return "\n".join(f"W{i}: {json.dumps(s.quote, ensure_ascii=False)}"
                         for i, s in enumerate(self._rows(new), 1))

    def link_format(self, new: Sequence[str]) -> dict:
        first = len(self.carried) + 1
        return _schema("changes", {
            f"W{i}": {"type": "string", "enum": ["none", *(f"W{j}" for j in range(1, i))]}
            for i in range(max(2, first), first + len(new))})

    def merged(self, new: Sequence[str], answer: object) -> list[dict]:
        """What she carries from now on. One line has changed another at most
        once, and the one it changed stays as what it differs from.

        Past `KEEP`, the lines only her own ear took for a request are let go
        before the ones that plainly are, and the oldest first. By age alone,
        three weeks of chat kept "Pizza. No shame." and let go of "don't tell me
        to go to sleep when I say I'm tired". A line that took another's place
        has its standing too."""
        rows = [*self.standing, *({"ref": self.lines[k].ref} for k in new)]
        words = [s.said for s in self._rows(new)]
        said = answer if isinstance(answer, dict) else {}
        gone: set[int] = set()
        for i in range(len(self.standing), len(rows)):
            target = str(said.get(f"W{i + 1}", ""))
            j = int(target[1:]) - 1 if target[:1] == "W" and target[1:].isdigit() else -1
            if (old := self.replaced.get(words[i])) in words[:i]:
                j = words.index(old)
            if 0 <= j < i and j not in gone:
                rows[i] = {**rows[i], "was": rows[j]["ref"]}
                gone.add(j)
        sure = [*self.sure, *(k in self.known for k in new)]
        left = [i for i in range(len(rows)) if i not in gone]
        # A stable sort: within each kind they stay in the order they were said.
        left.sort(key=lambda i: "was" in rows[i] or sure[i])
        return [rows[i] for i in sorted(left[-KEEP:])]


def _state(root: Path) -> dict:
    saved = read_json(root / STATE, {})
    return saved if isinstance(saved, dict) else {}


def _carried(cfg, policy: Policy) -> list[tuple[dict, Source]]:
    """Kept requests whose line still stands where she heard it."""
    out = []
    rows = _state(cfg.vault_dir).get("wishes")
    for row in rows if isinstance(rows, list) else []:
        try:
            if source := development.resolve(cfg, policy, row["ref"]):
                out.append((row, source))
        except (KeyError, TypeError, ValueError, OSError):
            continue
    return out


def evening(cfg, day: str) -> Evening | None:
    """The lines she has not gone over, or None when there are none."""
    if not development.enabled(cfg) or cfg.retrieval_k <= 0 or not development.is_canonical_day(day):
        return None
    root = cfg.vault_dir
    policy, learned = Policy(root), development.learned(root)
    heard = _state(root).get("heard")
    heard = set(heard) if isinstance(heard, list) else set()
    fresh: list[tuple[Source, str]] = []
    for offset in range(DAYS):
        stamp = (date.fromisoformat(day) - timedelta(days=offset)).isoformat()
        fresh = [(s, t) for s, t in development.owner_lines(root, stamp, policy, cfg.user_name)
                 if s.ref["digest"] not in heard] + fresh
    fresh = fresh[-NIGHT:]
    if not fresh:
        return None
    carried = _carried(cfg, policy)
    return Evening({f"L{i}": s for i, (s, _) in enumerate(fresh, 1)},
                   frozenset(f"L{i}" for i, (_, t) in enumerate(fresh, 1)
                             if development.is_feedback(t, learned)),
                   tuple(row for row, _ in carried), tuple(s for _, s in carried),
                   development.replaced(root),
                   tuple(development.is_feedback(s.quote, learned) or s.said in learned
                         for _, s in carried))


def keep(vault: MindVault, cfg, night: Evening, new: Sequence[str], links: object, *,
         judged: Collection[str]) -> None:
    """Save what she carries. `judged` are the lines she gave an answer about:
    one she never went over is offered again, and a known request is kept anyway."""
    if not development.enabled(cfg) or vault.vault != cfg.vault_dir:
        return
    policy = Policy(vault.vault)
    rows = [row for row in night.merged(new, links)
            if development.resolve(cfg, policy, row["ref"])]       # forgotten meanwhile
    saved = _state(vault.vault).get("heard")
    heard = [*(saved if isinstance(saved, list) else []),
             *(s.ref["digest"] for k, s in night.lines.items() if k in judged or k in new)]
    vault.write_json(STATE, {"wishes": rows, "heard": list(dict.fromkeys(heard))[-HEARD_CAP:]})


def note(cfg, *, settings: bool = False) -> str:
    """The last thing a reply reads: what they asked, in their exact words.

    Never her reading of them. A rule she made of two lines joined the one they
    took back to the one they meant. Not matched to the message either: "don't
    end on a question" is about every reply and resembles none, and putting the
    nearest first or last changed nothing. The place is what makes it work: the
    same words among the memories lost to the length note every time.

    `settings` is whether they have set how to talk by hand (§43.2), which
    outranks anything gathered from what they said."""
    if not development.enabled(cfg) or not (cfg.vault_dir / STATE).is_file():
        return ""
    try:
        policy = Policy(cfg.vault_dir)
        subjects = []
        for row, source in _carried(cfg, policy):
            was = development.resolve(cfg, policy, row["was"]) if row.get("was") else None
            subjects.append([*([was.quote] if was else []), source.quote])
    except Exception:
        log.warning("What they asked of her is unavailable", exc_info=True)
        return ""
    return wording(subjects, settings=settings)


def wording(subjects: Sequence[Sequence[str]], *, settings: bool = False) -> str:
    """The note itself. Several are a list, oldest first. Run together as one
    sentence each was followed less often than alone (29 in 48 against 37), and
    listed as often."""
    told = [said for said in subjects if said]
    rank = ("after the settings they chose above" if settings
            else "even over the note on length")
    if len(told) == 1:
        *before, now = told[0]
        return f"“{now}”" + "".join(
            f" It replaces what they said before where the two differ: “{old}”" for old in before
        ) + f" If this reply is one it is about, follow it, {rank}. Never mention it."
    if not told:
        return ""
    return (f"these are separate; use only the ones this reply is about, {rank}, and never "
            "mention them:\n" + "\n".join(f"- “{now}”" + "".join(
                f" (changes what they said before: “{old}”)" for old in before)
                for *before, now in told))
