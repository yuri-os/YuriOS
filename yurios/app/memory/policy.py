"""Owner decisions and evidence shared by retrieval, extraction and DREAM (SPEC §42).

Markdown remains the working memory. A decision references the actual statement
and its evidence, never a search query, line number or transient vector id.
"""
from __future__ import annotations

import datetime
import hashlib
import json
import re
from pathlib import Path

from yurios.app import vaultgit

LEDGER = "state/memory_decisions.json"
FACT = re.compile(r"^-\s+(?:\((\d{4}-\d{2}-\d{2})\)\s+)?(.+)$")


def digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def key(kind: str, text: str) -> str:
    return digest(kind + "\n" + text.strip())[:32]


def read(path: Path) -> str:
    if path.is_symlink():
        raise ValueError("Memory links are not supported")
    return path.read_text(encoding="utf-8") if path.is_file() else ""


def ledger(vault: Path) -> dict:
    raw = read(vault / LEDGER)
    data = json.loads(raw) if raw else {"version": 1, "history": [], "sources": {}, "timed": []}
    if data.get("version") != 1:
        raise ValueError("Unknown memory decision format")
    return data


def save(vault: Path, data: dict) -> None:
    vaultgit.atomic_write(vault / LEDGER, json.dumps(data, ensure_ascii=False, indent=2))


def facts(md: str):
    for i, line in enumerate(md.splitlines(), 1):
        m = FACT.fullmatch(line.strip())
        if m:
            try:
                day = datetime.date.fromisoformat(m[1]).isoformat() if m[1] else ""
            except ValueError:
                day = ""
            yield i, day, m[2].strip()


def selectors(vault: Path) -> list[str]:
    """Older literal tombstones remain in force, including manual edits."""
    raw = read(vault / "memory/semantic/forgotten.md")
    return [m[1].rsplit("  —", 1)[0].strip() for line in raw.splitlines()
            if (m := re.match(r"###\s+\d{4}-\d{2}-\d{2}\s+forgot:\s*(.+)", line))]


def normalized(text: str) -> str:
    value = " ".join(re.sub(r"(?<=\s)/(?=\s)", " ", text.casefold()).split())
    # A punctuation-only chat line is still a specific message.
    return value.strip(" .!?") or value


def hashes(*pieces: str) -> list[str]:
    return [digest(normalized(s)) for s in pieces]


#: A message hash only identifies one exchange when the message says enough.
#: "Yes!" or "Sounds good." recur, so a short message is matched only beside
#: the other half of the exchange it was excluded with.
SPECIFIC_WORDS = 4


def matches_claim(text: str, excluded: set[str], messages: set[str]) -> bool:
    """Compare a complete claim. A word inside another claim is a different fact."""
    value = normalized(text)
    return value in excluded or (len(value.split()) >= SPECIFIC_WORDS and digest(value) in messages)


def _forms(piece: str) -> list[str]:
    """The normalized texts one journal piece, chat line or message may be."""
    value = normalized(re.sub(r"^### \d\d:\d\d\s+", "", piece.strip()).removeprefix("- "))
    return [t for t in (value, value.partition(": ")[2]) if t]


class Policy:
    """A snapshot for one operation. Refresh after yielding to a model."""

    def __init__(self, vault: Path, stones: list[str] | None = None):
        self.literals = tuple(t.casefold() for t in
                              (selectors(vault) if stones is None else stones) if t)
        data = ledger(vault)
        self.excluded: set[str] = set()
        self.messages: set[str] = set()
        self.pairs: set[tuple[str, str]] = set()
        self.transient: set[str] = set()
        self.protected: set[str] = set()
        for event in data["history"]:
            for old in event.get("retired", []):
                self.excluded.add(normalized(old))
            self.messages.update(event.get("hashes", []))
            if len(event.get("hashes", [])) > 1:
                self.pairs.update((event["hashes"][0], h) for h in event["hashes"][1:])
            if event.get("transient"):
                self.transient.add(event["transient"])
        for source in data["sources"].values():
            if source.get("owner"):
                self.protected.add(normalized(source["owner"]))
        self.excluded.difference_update(self.protected)
        self.excluded.discard("")
        self.messages.discard(digest(""))
        self.active = bool(self.literals or self.excluded or self.messages)

    def claim_blocked(self, text: str) -> bool:
        if not self.active:
            return False
        return any(t in text.casefold() for t in self.literals) or (
            normalized(text) not in self.protected
            and matches_claim(text, self.excluded, self.messages))

    def may_learn(self, text: str) -> bool:
        return not self.claim_blocked(text) and digest(normalized(text)) not in self.transient

    def _specific(self, forms: list[str]) -> bool:
        return any(len(t.split()) >= SPECIFIC_WORDS and digest(t) in self.messages for t in forms)

    def said(self, pieces: list[str]) -> bool:
        """Whether these messages are an excluded one, or an excluded exchange."""
        if not self.messages:
            return False
        if any(self._specific(_forms(p)) for p in pieces):
            return True
        return len(pieces) == 2 and self.paired(*pieces)

    def paired(self, first: str, second: str) -> bool:
        """Whether two messages are both halves of one excluded exchange."""
        if not self.pairs:
            return False
        a, b = ({digest(t) for t in _forms(p)} for p in (first, second))
        return any((left, right) in self.pairs for left in a for right in b)

    def exchange_blocked(self, user_msg: str, reply: str) -> bool:
        return (self.said([user_msg, reply]) or self.blocked(user_msg)
                or self.blocked(reply))

    def blocked(self, text: str) -> bool:
        if not self.active:
            return False
        if any(t in text.casefold() for t in self.literals):
            return True
        if self.messages:
            if normalized(text) in self.protected:
                return False
            # A whole message, or a journal line's two halves.
            if self.said(text.split("  ⇄  ")):
                return True
            # Older index entries preserve line breaks inside both messages.
            # Try only possible speaker boundaries and verify the whole hash.
            if "  ⇄  " not in text:
                for boundary in re.finditer(r"\n(?=[^:\n]+: )", text):
                    if self.said([text[:boundary.start()], text[boundary.end():]]):
                        return True
        for line in text.replace("  ⇄  ", "\n").splitlines():
            match = FACT.fullmatch(line.strip())
            value = match[2] if match else line.strip()
            if normalized(value) in self.protected:
                continue
            if matches_claim(value, self.excluded, self.messages):
                return True
            # The prefix in a rendered conversation is metadata. A retired
            # name cannot invalidate every line spoken under that name.
            if not match and ("  ⇄  " in text or "\n" in text.strip()):
                if any(t in self.excluded or self._specific([t]) for t in _forms(line)):
                    return True
        return False

    def clean(self, text: str) -> str:
        if not self.active:
            return text
        lines = text.splitlines(keepends=True)
        # Deferred summary windows arrive as adjacent labelled messages.
        skip: set[int] = set()
        if self.pairs:
            for i, (a, b) in enumerate(zip(lines, lines[1:])):
                if ": " in a and ": " in b and self.paired(a, b):
                    skip.update((i, i + 1))
        return "".join(line for i, line in enumerate(lines)
                       if i not in skip and not self.blocked(line))


def clean(vault: Path, text: str) -> str:
    return Policy(vault).clean(text)


def corrected_facts(vault: Path):
    """A journal fact corrected into the profile keeps its search entry."""
    sources = ledger(vault)["sources"]
    for i, line in enumerate(read(vault / "soul/USER.md").splitlines(), 1):
        text = line.strip().removeprefix("- ").strip()
        source = sources.get(key("profile", text), {})
        if source.get("from_fact") and source.get("owner") == text:
            when = datetime.datetime.fromisoformat(source["date"])
            yield dict(id=key("fact", text), kind="fact", text=text,
                       source_path="soul/USER.md", source_span=f"{i}-{i}",
                       created_at=(when if when.tzinfo else when.astimezone()).isoformat(),
                       salience=2.0)
