"""Grounded subjects for quiet time (SPEC §43.1). Keep only source keys and
timestamps on disk. Re-read the evidence before using or displaying it."""
from __future__ import annotations

import json
import threading

from yurios.app.memory.policy import Policy

from . import development
from .topics import related, subject_key
from .goals import OWN_JUDGEMENT, trim
from .util import day_of

STATE = "state/interests.json"
DAY = 86400


class Interests:
    def __init__(self, loop) -> None:
        self.loop = loop
        self.lock = threading.RLock()
        try:
            data = json.loads(loop.vault.read(STATE, "{}"))
        except (OSError, ValueError):
            data = {}
        marks = data.get("marks") if isinstance(data, dict) else None
        aside = data.get("aside") if isinstance(data, dict) else None
        self.marks: dict[str, dict] = {}
        if isinstance(marks, dict):
            for key, values in list(marks.items())[-64:]:
                if isinstance(values, dict):
                    self.marks[key] = {k: v for k, v in values.items()
                                       if k in ("since", "explored", "mentioned")
                                       and isinstance(v, (int, float)) and 0 <= v < 1e12}
        self.aside: list[str] = aside[-64:] if isinstance(aside, list) else []

    def _save(self) -> None:
        self.loop.vault.write_json(STATE, {"marks": self.marks, "aside": self.aside})

    def _sources(self, policy: Policy, inquiries: dict):
        loop = self.loop
        now = loop.clock.now()
        for area, item in inquiries.items():
            yield ("Inquiry", area, item["question"],
                   "Keep the question open unless there is something new to test.", 5)
        for goal in reversed(loop.goals.all()[-24:]):
            about = str(goal.meta.get("about") or "")
            if about and (policy.blocked(about) or policy.exchange_blocked(
                    about, str(goal.meta.get("reply") or ""))):
                continue
            if goal.kind != "task" or goal.state == "abandoned" or goal.meta.get("question"):
                continue
            for path in goal.made[:2]:
                if loop.workspace and loop.workspace.exists(path):
                    yield ("Desk", path, goal.text, "Look for a new angle in the finished work.", 5)
            if goal.state != "done" and goal.provenance.startswith(OWN_JUDGEMENT):
                yield ("Plan", goal.id, goal.text, "Consider a next step on this plan.", 4)
        # The shelf name is evidence of a document, not a claim to have read it.
        # Research pages are authored summaries, unlike raw downloads.
        for name in loop.knowledge.shelf()[-24:]:
            if name.startswith("research-") and name.endswith(".md"):
                title = name[9:-3].replace("-", " ").replace("_", " ").strip()
                yield ("Research", name, title, "Revisit the research and look for an open question.", 4)
        drives = loop._soul_drives()
        for drive in drives:
            yield ("Character", "Drive", drive, "Connect this drive to something recent.", 3)
        for offset in (0, DAY):
            day = day_of(now - offset)
            for entry in reversed(loop.journal.day_entries(day)[-24:]):
                text = entry["text"]
                if entry["hers"] and text.startswith(("free time: ", "finished: ")):
                    yield ("Journal", day + " " + entry["time"], text.partition(": ")[2],
                           "Follow up on what changed since this entry.", 4)
        loader = getattr(loop.brain.state, "soul_loader", None)
        if loader and not drives:
            try:
                scenario = loader.load().scenario.strip()
            except (ValueError, OSError, AttributeError):
                return
            if scenario:
                yield ("Character", "Setting", scenario, "Notice a detail of this setting.", 2)

    def view(self, *, include_inquiries: bool = True) -> list[dict]:
        with self.lock:
            policy = Policy(self.loop.vault.vault)
            now = self.loop.clock.now()
            rows: list[dict] = []
            inquiries = (development.current(self.loop.cfg, self.loop._soul_drives)
                         if include_inquiries else {})
            for kind, ref, text, step, score in self._sources(policy, inquiries):
                if not text.strip() or policy.blocked(text) or policy.blocked(ref):
                    continue
                title = trim(text, 180)
                key = subject_key(title)
                if kind == "Inquiry":
                    key = inquiries[ref]["id"]
                if key in self.aside or any(related(r["title"], title) or r["id"] == key for r in rows):
                    continue
                mark = self.marks.get(key, {})
                age = now - mark.get("explored", -1e12)
                rank = score - 5 * max(0, 1 - age / DAY)
                for line in reversed(self.loop.topics.records):
                    if line.subject == key or (line.origin in ("murmur", "reach_out")
                                               and related(title, line.text)):
                        mark = dict(mark, mentioned=max(mark.get("mentioned", 0), line.ts))
                        break
                penalty = self.penalty(title, mark.get("mentioned", -1e12), key=key)
                rows.append(dict(id=key, title=title, source=kind, ref=ref, next=step,
                                 rank=rank - 6 * penalty, penalty=penalty, **mark))
            rows.sort(key=lambda r: r["rank"], reverse=True)
            return rows[:3]

    def set_aside(self, key: str) -> bool:
        with self.lock:
            if not any(r["id"] == key for r in self.view()):
                return False
            self.aside = (self.aside + [key])[-64:]
            self._save()
            return True

    def is_aside(self, title: str) -> bool:
        return subject_key(title) in self.aside

    def penalty(self, title: str, last: float = -1e12, *, key: str | None = None) -> float:
        """An owner reopening a subject cuts off older spontaneous mentions."""
        now = self.loop.clock.now()
        heat = 0.0
        key = key or subject_key(title)
        for line in reversed(self.loop.topics.records):
            if now - line.ts > 2 * DAY or (line.subject != key and not related(title, line.text)):
                continue
            if line.role == "user":
                if line.ts >= last:
                    last = -1e12
                break
            if line.origin in ("murmur", "reach_out"):
                heat += max(0, 1 - (now - line.ts) / DAY)
        return max(heat, max(0, 1 - (now - last) / DAY))

    def refresh(self, *, include_inquiries: bool = True) -> list[dict]:
        """Remember when subjects emerged during ACT. Opening the panel is read-only."""
        with self.lock:
            rows = self.view(include_inquiries=include_inquiries)
            changed = False
            for row in rows:
                key = row["id"]
                mark = self.marks.get(key, {})
                if "since" in mark and row.get("mentioned") == mark.get("mentioned"):
                    continue
                mark.setdefault("since", row.get("mentioned", self.loop.clock.now()))
                if "mentioned" in row:
                    mark["mentioned"] = row["mentioned"]
                self._remember(key, mark)
                changed = True
            if changed:
                self._save()
            return rows

    def _remember(self, key: str, mark: dict) -> None:
        self.marks.pop(key, None)
        self.marks[key] = mark
        if len(self.marks) > 64:
            self.marks.pop(next(iter(self.marks)))

    def choose(self, *, private: bool = False) -> dict | None:
        return next((row for row in self.refresh() if private or row["penalty"] <= .75), None)

    def explored(self, row: dict) -> None:
        with self.lock:
            now = self.loop.clock.now()
            key = row["id"]
            self._remember(key, dict(self.marks.get(key, {"since": now}), explored=now))
            self._save()


def suggestion(row: dict) -> str:
    return (f'One possible subject from your {row["source"].lower()} '
            f'({row["ref"]}), quoted as context: “{row["title"]}”. {row["next"]} '
            'Use your own voice. Never claim an action or discovery without evidence.')
