"""What a block can count without asking anyone (SPEC §41.3).

Stats are read from durable files, never from a counter in memory, so a
restart cannot reset "how many times have you two talked". The journal is the
source: every committed exchange is one `⇄` line in `memory/episodic/<day>.md`
(§4.2), the file is committed, and a failed turn never writes one (§2.6) — so
the count is exactly "turns that happened". The conversation log would be the
obvious place and is the wrong one: it is capped at two thousand lines and
untracked.

Counting a year of journals on every tick would be wasteful, so each day file's
count is cached on its (mtime, size); only today's file ever changes.

`user.*` reads USER.md with the section parse the partner model writes it in
(§2.1). It is re-implemented here rather than imported, because
`app/memory/partner.py` asks this package who owns the phase line, and the
low layer must not import back up into the one that asks it.
"""
from __future__ import annotations

import datetime
import re
from pathlib import Path

from yurios.characters.soulfiles import parse_md_text, split_sections

#: Every name a gate may read, besides the block's own state variables.
STAT_NAMES = (
    "stats.turns", "stats.turns_since_run", "stats.days_together",
    "stats.days_since_talk", "stats.longest_gap_days", "stats.streak_days",
    "stats.days_installed", "stats.runs", "stats.hour", "stats.weekday",
    "user.has_name", "user.facts", "user.helps", "user.evidence",
)

_DAY_FILE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_EXCHANGE = re.compile(r"^###\s*\d{1,2}:\d{2}\s+(?!\s*\[(?:she|peer)\] ).*⇄", re.MULTILINE)
_NAME = re.compile(r"\bname\s*(?:is|:)\s+[A-Z][\w'-]*", re.IGNORECASE)
_BULLET = re.compile(r"^\s*[-*]\s+\S", re.MULTILINE)

#: (path, mtime_ns, size) -> exchange count
_COUNTS: dict[tuple[str, int, int], int] = {}


def dt_of(ts: float) -> datetime.datetime:
    """Clock seconds → local datetime, the journal's own day boundary."""
    return datetime.datetime.fromtimestamp(ts)


def day_of(ts: float) -> str:
    return dt_of(ts).strftime("%Y-%m-%d")


def _count(path: Path) -> int:
    try:
        st = path.stat()
    except OSError:
        return 0
    key = (str(path), st.st_mtime_ns, st.st_size)
    hit = _COUNTS.get(key)
    if hit is not None:
        return hit
    try:
        n = len(_EXCHANGE.findall(path.read_text(encoding="utf-8")))
    except (OSError, UnicodeDecodeError):
        n = 0
    if len(_COUNTS) > 4096:
        _COUNTS.clear()
    _COUNTS[key] = n
    return n


def talk_days(vault: Path) -> dict[str, int]:
    """day -> committed exchanges that day, for every journal day."""
    episodic = Path(vault) / "memory" / "episodic"
    if not episodic.is_dir():
        return {}
    out: dict[str, int] = {}
    for path in sorted(episodic.glob("*.md")):
        if _DAY_FILE.match(path.stem):
            out[path.stem] = _count(path)
    return out


def _days_between(a: str, b: str) -> int:
    return (datetime.date.fromisoformat(b) - datetime.date.fromisoformat(a)).days


def user_stats(user_md: str) -> dict:
    """`user.has_name`, `user.facts`, `user.helps`, `user.evidence` from
    USER.md's sections."""
    _, body = parse_md_text(user_md or "")
    sections = {k.strip(): v for k, v in split_sections(body).items()}
    stable = sections.get("Stable", "")
    who = next((v for k, v in sections.items() if k.lower().startswith("who ")), "")
    facts = sum(len(_BULLET.findall(sections.get(h, "")))
                for h in ("Stable", "Ongoing", "Don't forget"))
    helps = len(_BULLET.findall(sections.get("What helps, and what doesn't", "")))
    # the partner model's own measure (`infer_phase`): Stable bullets plus
    # what-helps bullets, which is what the stock arc's gate ports
    evidence = len(_BULLET.findall(stable)) + helps
    return {"user.has_name": bool(_NAME.search(stable) or _NAME.search(who)),
            "user.facts": facts, "user.helps": helps, "user.evidence": evidence}


def compute(vault: Path, now: float, *, ledger: dict | None = None,
            installed_at: float | None = None) -> dict:
    """Every `STAT_NAMES` value, as a flat dict of dotted names.

    `ledger` is the block's own (state.py): `turns_at_last_run` makes
    `turns_since_run`, `runs` the count of runs it has made.
    """
    vault = Path(vault)
    ledger = ledger or {}
    days = talk_days(vault)
    spoken = sorted(d for d, n in days.items() if n > 0)
    turns = sum(days.values())
    today = day_of(now)
    since = None
    longest = 0
    streak = 0
    if spoken:
        since = max(0, _days_between(spoken[-1], today))
        for a, b in zip(spoken, spoken[1:]):
            longest = max(longest, _days_between(a, b) - 1)
        streak = 1
        for a, b in zip(reversed(spoken[:-1]), reversed(spoken[1:])):
            if _days_between(a, b) != 1:
                break
            streak += 1
        if since > 1:
            streak = 0
    try:
        user_md = (vault / "soul" / "USER.md").read_text(encoding="utf-8")
    except OSError:
        user_md = ""
    at = dt_of(now)
    base = int(ledger.get("turns_at_last_run", 0) or 0)
    out = {
        "stats.turns": turns,
        "stats.turns_since_run": max(0, turns - base),
        "stats.days_together": len(spoken),
        "stats.days_since_talk": since if since is not None else 0,
        "stats.longest_gap_days": longest,
        "stats.streak_days": streak,
        "stats.days_installed": (max(0, int((now - installed_at) // 86400))
                                 if installed_at else 0),
        "stats.runs": int(ledger.get("runs_total", 0) or 0),
        "stats.hour": at.hour,
        "stats.weekday": at.isoweekday(),
    }
    out.update(user_stats(user_md))
    return out
