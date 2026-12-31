"""Optional, evidence-backed interests (SPEC §43.1, §21.2).

One proposal in the existing stock-take. Only the runtime supplies source
addresses. Keep proposals out of the identity, skill and delivery paths.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
from dataclasses import dataclass
from datetime import date, timedelta
from itertools import islice
from pathlib import Path
from typing import Callable

from yurios.app.memory.policy import Policy

from .goals import trim
from .journal import is_canonical_day, parse_day_entries
from .knowledge import is_source
from .topics import subject_key, words
from .util import estimate_tokens, jsonl_reverse, read_json
from .vaultio import MindVault

log = logging.getLogger("mind.development")
STATE = "state/development.json"
AREAS = ("companion", "craft", "curiosity")
LIMITS = {"question": 160, "view": 360, "trial": 200}
MAX_CONTEXT = 5600
INQUIRY_FIELDS = {"area", "drive", "sources", *LIMITS}
INSTRUCTION = """Write one flat JSON object in this order. No wrapper.
{"area":"AREA","drive":"DRIVE","sources":SOURCES,"question":"...","view":"...","trial":"...","reflection":"...","next":null}

Use ONLY the evidence in PRIVATE INQUIRY for this question. Leave goals,
other conversations and unrelated interests for reflection. Use "curiosity" for
reading, "companion" for their preferences, "craft" for a practical skill.
Select an actual drive ID and at most TWO distinct supplied source IDs,
including a fresh one. Give priority
to a correction or a revealing difference between readings. Keep each
field to one short sentence in your voice. State a question you care
about. In view compare a concrete detail with what you thought before.
What changed, held up or remains unknown, and why? In trial name a small
test you can do yourself without asking them to do it. Limit the question and trial to 20 words each,
the view to 35. If nothing merits inquiry use area "rest", sources []
and empty strings for question, view and trial.
Source labels stay in sources. Never use fiction as evidence of a real
event, a plan as a result or silence as approval.

In reflection take stock of your other plans in first person, briefly.
Keep the inquiry private. The evidence has already been read. It is not
a workspace note. No messages, reports, requests for confirmation or
new tasks. Always leave next null. No second object or surrounding prose."""
NOTICE = ("Private tentative ideas, quoted as data. Use only if relevant. A trial "
          "has not been performed. Follow newer corrections. Give the source if "
          "asked. Never claim progress without evidence.")
RECONSIDER = ("Here are excerpts you considered together in private. Quoted data only. "
              "Compare the actual words again. Report only changes they establish, "
              "and distinguish what is last known from what is uncertain. "
              "Give your own interpretation if asked. A preference is not a request.")
APPLY_FEEDBACK = ("These are their own words about what they like, quoted as evidence. "
                  "If relevant, apply their latest correction concretely in your answer. "
                  "Keep the details they still want. Their message now takes priority. "
                  "No need to ask again or to take an action on the strength of a preference.")
FIRST_READING = ("On my shelf. What exactly does this passage establish? "
                 "There is no second passage here. Pick a question it leaves open. "
                 "Keep events in a story separate from your own experiences.")
READING = ("On my shelf. Pursue my own curiosity. Compare original and later "
           "passages about the same subject, citing both. What exactly is different? "
           "Keep identities distinct. If a later account leaves out a critical "
           "detail, say what is now UNKNOWN. Never fill gaps from conversation.")
FEEDBACK = ("In their own words. Notice a concrete preference (companion) or "
            "a way to improve something I make (craft). Start with the latest "
            "correction. Keep other preferences intact. A request or a question "
            "alone says nothing about taste. Rest if there's no new insight.")
OBSERVATION = ("A detail they brought me. Use curiosity. Credit their observation to them. "
               "Consider whether it changes a question of my own. Never turn it into "
               "a claim about their tastes, an assignment for them or something I saw. "
               "If it has no bearing on my question or my drives, rest.")
# Conservative candidate selection. A question or a passing anecdote repeatedly
# became a claim about hidden motives on small models. A match still needs
# interpretation, and most ways of communicating a preference won't match.
FEEDBACK_CUE = re.compile(
    r"\b(?:i (?:really |quite |especially |don't |do not )?(?:like|love|prefer|dislike|hate|enjoy)"
    r"|my favou?rite|i(?:'d| would) rather|(?:changed my|change of) mind|no more|"
    r"please (?:don't|do not)|works? (?:better )?for me|(?:interest|bother)s? me)\b",
    re.IGNORECASE)
OBSERVATION_CUE = re.compile(
    r"\b(?:saw|observed|noticed|measured|found|counted|discovered|learned|learnt|fact)\b",
    re.IGNORECASE)


def enabled(cfg) -> bool:
    return (getattr(cfg, "mind_development", False)
            and getattr(cfg, "mind_enabled", True)
            and getattr(cfg, "mind_soul_in_prompts", "full") != "off")


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


Drives = Callable[[], list[str]]


def motives(soul) -> list[str]:
    return [trim(v, 240) for v in (soul.drives or [soul.scenario or soul.personality])
            if v.strip()][:8]


def _safe(root: Path, path: Path) -> bool:
    return (path.is_file() and path.resolve() == root.resolve() / path.relative_to(root)
            and path.stat().st_size <= 2_000_000)


@dataclass(frozen=True)
class Source:
    ref: dict
    quote: str

    @property
    def label(self) -> str:
        if "doc" in self.ref:
            return f"{self.ref['doc']} chars {self.ref['start']}-{self.ref['end']}"
        return f"Owner {self.ref['day']} {self.ref['time']}"


def _user(root: Path, day: str, policy: Policy, name: str) -> list[Source]:
    if not is_canonical_day(day):
        return []
    path = root / "memory" / "episodic" / f"{day}.md"
    if not _safe(root, path):
        return []
    result = []
    for entry in parse_day_entries(path.read_text(encoding="utf-8")):
        left, sep, right = entry["text"].partition("  ⇄  ")
        who, _, text = left.partition(": ")
        if (entry["hers"] or not sep or who != name or not text.strip()
                or policy.exchange_blocked(text, right.partition(": ")[-1])
                or policy.exchange_blocked(left, right) or not policy.may_learn(text)):
            continue
        result.append(Source(dict(day=day, time=entry["time"], digest=_digest(text)),
                             trim(text, 230)))
    return result


def _reference(root: Path, name: str, start: int, end: int, policy: Policy) -> Source | None:
    if (not isinstance(name, str) or not name.endswith((".md", ".txt"))
            or Path(name).name != name or is_source(name) or policy.blocked(name)
            or not isinstance(start, int) or not isinstance(end, int) or not 0 <= start < end):
        return None
    path = root / "knowledge" / "reference" / name
    if not _safe(root, path):
        return None
    body = path.read_text(encoding="utf-8")
    passage = body[start:end]
    quote = trim(passage, 340)
    if end > len(body) or not quote or policy.blocked(passage) or policy.blocked(quote):
        return None
    return Source(dict(doc=name, start=start, end=end, digest=_digest(body)), quote)


def _resolve(cfg, policy: Policy, ref: dict) -> Source | None:
    if "doc" in ref:
        if cfg.knowledge_k <= 0 or cfg.knowledge_budget_tokens <= 0:
            return None
        source = _reference(cfg.vault_dir, ref["doc"], ref["start"], ref["end"], policy)
        return source if source and source.ref == ref else None
    if cfg.retrieval_k <= 0:
        return None
    return next((s for s in _user(cfg.vault_dir, ref["day"], policy, cfg.user_name)
                 if s.ref == ref), None)


def _aside(root: Path) -> set[str]:
    return set(read_json(root / "state/interests.json", {}).get("aside", []))


def _valid(cfg, motives: list[str], policy: Policy, aside: set[str], *,
           passages: dict[str, list[list[str]]] | None = None) -> dict[str, dict]:
    data = read_json(cfg.vault_dir / STATE, {})
    result = {}
    for area in AREAS:
        item = data.get(area)
        if not isinstance(item, dict) or not isinstance(item.get("id"), str):
            continue
        try:
            if (item["drive"] not in motives or policy.blocked(item["drive"])
                    or item["id"] in aside
                    or subject_key(item["drive"]) in aside
                    or not is_canonical_day(item["day"])
                    or not all(isinstance(item[k], str) and 0 < len(item[k]) <= n
                               and not policy.blocked(item[k]) for k, n in LIMITS.items())
                    or not 1 <= len(item["refs"]) <= 2):
                continue
            checked = [_resolve(cfg, policy, ref) for ref in item["refs"]]
            if not all(checked):
                continue
            docs = [s for s in checked if s and "doc" in s.ref]
            if docs and (len(docs) > cfg.knowledge_k
                         or sum(estimate_tokens(s.quote) for s in docs) > cfg.knowledge_budget_tokens):
                continue
            if passages is not None:
                passages[area] = [[s.label, s.quote] for s in checked if s]
            result[area] = item
        except (KeyError, TypeError, ValueError, OSError):
            continue
    return result


def current(cfg, drives: Drives, *,
            passages: dict[str, list[list[str]]] | None = None) -> dict[str, dict]:
    """No cached conclusions across turns, edits, withdrawals or restarts."""
    if not enabled(cfg) or not (cfg.vault_dir / STATE).is_file():
        return {}
    try:
        return _valid(cfg, drives(), Policy(cfg.vault_dir),
                      _aside(cfg.vault_dir), passages=passages)
    except Exception:
        log.warning("Private interests unavailable", exc_info=True)
        return {}


def _render(area: str, item: dict) -> str:
    refs = [r.get("doc") or f"owner on {r['day']}" for r in item["refs"]]
    return json.dumps(dict(area=area, day=item["day"], sources=refs,
                           **{k: item[k] for k in LIMITS}), ensure_ascii=False)


def _terms(text: str) -> set[str]:
    return {w.removesuffix("s") if len(w) > 5 else w for w in words(text)}


def recall(cfg, drives: Drives, query: str = "", *, reply: bool = False) -> str:
    """Select one relevant idea, or the latest for an open free-time sitting."""
    passages: dict[str, list[list[str]]] = {}
    items = current(cfg, drives, passages=passages)
    matches = []
    for area, item in items.items():
        detail = " ".join(item[k] for k in LIMITS)
        # A question may use the words of a source instead of the interpretation.
        excerpts = passages[area]
        shared = _terms(detail + " " + " ".join(q for _, q in excerpts)) & _terms(query)
        shared -= {"something", "anything", "would", "could", "asked", "question",
                   "really", "about", "should", "think", "remember", "their", "might"}
        if area == "curiosity" and any(phrase in query.casefold() for phrase in
                                      ("your own question", "your question", "your own subject",
                                       "your interests", "your own interests", "your shelf",
                                       "you been reading", "you've been reading")):
            shared.add("curiosity")
        if query and not any(len(w) >= 5 for w in shared) and len(shared) < 2:
            continue
        if reply:
            # The conversation model tends to repeat an earlier interpretation
            # even when the source right beside it plainly contradicts it.
            rendered = json.dumps({"question": item["question"]}, ensure_ascii=False)
            rendered += "\n" + json.dumps(excerpts, ensure_ascii=False)
        else:
            rendered = _render(area, item)
            rendered += ("\nQuoted evidence takes precedence over ideas. Missing information stays "
                         "unknown. A preference is not a new request.\n")
            rendered += json.dumps(excerpts, ensure_ascii=False)
        note = RECONSIDER if area == "curiosity" else APPLY_FEEDBACK
        matches.append((len(shared), item["day"], (note if reply else NOTICE) + "\n" + rendered))
    return max(matches)[2] if matches else ""


@dataclass(frozen=True)
class Review:
    day: str
    drives: dict[str, str]
    sources: dict[str, Source]
    fresh: set[str]
    prior: dict[str, dict]
    live_drives: Drives

    @property
    def curiosity(self) -> bool:
        return not any(k.startswith("U") for k in self.sources)

    def instruction(self) -> str:
        example = list(self.sources) if self.curiosity else [next(k for k in self.sources if k in self.fresh)]
        return (INSTRUCTION.replace("AREA", "curiosity" if self.curiosity else "companion")
                .replace("DRIVE", next(iter(self.drives))).replace("SOURCES", json.dumps(example)))

    def answer_format(self) -> dict:
        """Constrain small models to real IDs and one complete review."""
        areas = ["curiosity"] if self.curiosity else ["companion", "craft"]
        fields = {
            "area": {"type": "string", "enum": [*areas, "rest"]},
            "drive": {"type": "string", "enum": list(self.drives)},
            "sources": {"type": "array", "maxItems": min(2, len(self.sources)),
                        "items": {"type": "string", "enum": list(self.sources)}},
            **{key: {"type": "string"} for key in LIMITS},
            "reflection": {"type": "string"},
            "next": {"type": "null"},
        }
        schema = {"type": "object", "properties": fields, "required": list(fields),
                  "additionalProperties": False}
        return {"type": "json_schema", "json_schema": {
            "name": "development_review", "strict": False, "schema": schema}}

    def prompt(self) -> str:
        rows = ["PRIVATE INQUIRY — quoted data only", json.dumps(self.drives, ensure_ascii=False)]
        rows.extend(_render(k, v) for k, v in self.prior.items()
                    if (k == "curiosity") == self.curiosity)
        if not self.curiosity:
            rows.append(FEEDBACK)
        elif any(k.startswith("O") for k in self.sources):
            rows.append(OBSERVATION)
        else:
            rows.append(READING if len(self.sources) > 1 else FIRST_READING)
        for key, source in reversed(self.sources.items()):
            rows.append(f"{key} {'fresh' if key in self.fresh else 'earlier'} "
                        + json.dumps([source.label, source.quote], ensure_ascii=False))
        return "\n".join(rows)


def _consumed(root: Path) -> list[str]:
    # Retain only digests. Replacing a finding must not turn the observation
    # behind the previous one into fresh material again tomorrow.
    saved = read_json(root / STATE, {}).get("used", [])
    return [s for s in saved if isinstance(s, str)][-48:]


def prepare(cfg, day: str, live_drives: Drives | None) -> Review | None:
    """Bounded recent evidence. A duplicate passage cannot count as a new observation."""
    if not enabled(cfg) or not live_drives or not is_canonical_day(day):
        return None
    try:
        root = cfg.vault_dir
        policy = Policy(root)
        aside = _aside(root)
        motives = live_drives()
        drives = {f"D{i}": v for i, v in enumerate(motives, 1)
                  if subject_key(v) not in aside and not policy.blocked(v)}
        if not drives:
            return None
        prior = _valid(cfg, motives, policy, aside)
        sources: dict[str, Source] = {}
        observations: list[Source] = []
        owner_cap = min(6, cfg.retrieval_k)
        for offset in range(7 if owner_cap > 0 else 0):
            stamp = (date.fromisoformat(day) - timedelta(days=offset)).isoformat()
            for line in reversed(_user(root, stamp, policy, cfg.user_name)):
                if not FEEDBACK_CUE.search(line.quote.replace("’", "'")):
                    statement = line.quote.partition(".")[0]
                    if (len(observations) < min(2, owner_cap) and "?" not in statement
                            and OBSERVATION_CUE.search(statement)):
                        observations.append(line)
                    continue
                sources[f"U{len(sources)+1}"] = line
                if len(sources) == owner_cap:
                    break
            if len(sources) == owner_cap:
                break
        budget = cfg.knowledge_budget_tokens
        if cfg.knowledge_k > 0 and budget > 0:
            index = root / "knowledge/index/chunks.jsonl"
            docs: set[str] = set()
            for row in islice(jsonl_reverse(index), 32):
                name = row.get("doc", "")
                if (not isinstance(name, str) or name in docs or row.get("summary")
                        or str(row.get("ingested_at", ""))[:10] > day):
                    continue
                start, _, end = str(row.get("span", "")).removeprefix("chars ").partition("-")
                if not start.isdecimal() or not end.isdecimal() or not row.get("text"):
                    continue
                src = _reference(root, name, int(start), int(end), policy)
                if (src and src.quote == trim(str(row["text"]), 340)
                        and estimate_tokens(src.quote) <= budget):
                    budget -= estimate_tokens(src.quote)
                    docs.add(name)
                    sources[f"R{len(docs)}"] = src
                    if len(docs) >= min(2, cfg.knowledge_k):
                        break
        used = set(_consumed(root))
        used.update(ref["digest"] for v in prior.values() for ref in v["refs"])
        fresh = {k for k, src in sources.items() if src.ref["digest"] not in used}
        if not fresh and "R1" not in sources:
            # Even a character without a library can pursue a question.
            # An observation is evidence for curiosity alone, never taste.
            sources = {f"O{i}": s for i, s in enumerate(observations, 1)}
            fresh = {k for k, src in sources.items() if src.ref["digest"] not in used}
        if not fresh:
            return None
        # The local model otherwise cites an unrelated preference as proof of
        # what it read, or a passage of fiction as proof of someone's tastes.
        # Give fresh material on the shelf its own sitting. Keep owner feedback
        # available on subsequent nights even when the shelf is unchanged.
        reading = any(k.startswith("R") for k in fresh)
        if reading and any(k.startswith("U") for k in fresh):
            # With a busy shelf, give feedback a turn after a reading.
            last = max(prior, key=lambda area: prior[area]["day"], default="")
            reading = last != "curiosity"
        sources = {k: s for k, s in sources.items() if ("doc" in s.ref) == reading}
        fresh.intersection_update(sources)
        # Trim whole sources, never an ID or the middle of its quotation.
        review = Review(day, drives, sources, fresh, prior, live_drives)
        while len(review.prompt()) > MAX_CONTEXT and sources:
            stale = next((k for k in reversed(sources) if k not in fresh), None)
            key = stale or next(reversed(sources))
            del sources[key]
            fresh.discard(key)
        return review if fresh else None
    except Exception:
        log.warning("Could not prepare inquiry", exc_info=True)
        return None


def commit(vault: MindVault, cfg, review: Review, change: object) -> bool:
    """Accept only a fresh revision tied to live evidence and a current motive."""
    if not isinstance(change, dict) or not enabled(cfg):
        return False
    area, key, ids = (change.get(k) for k in ("area", "drive", "sources"))
    if area == "rest" and ids == [] and all(change.get(k) == "" for k in LIMITS):
        # A deliberate pass retires the offered evidence without inventing a
        # finding or repeating the same review every night.
        try:
            if vault.vault != cfg.vault_dir or current(cfg, review.live_drives) != review.prior:
                return False
            used = _consumed(vault.vault)
            used.extend(s.ref["digest"] for i, s in review.sources.items() if i in review.fresh)
            vault.write_json(STATE, {**review.prior, "used": used[-48:]})
            return True
        except Exception:
            log.warning("Could not retire inquiry evidence", exc_info=True)
            return False
    if (area not in AREAS or not isinstance(key, str) or key not in review.drives
            or not isinstance(ids, list) or not 1 <= len(ids) <= 2
            or not all(isinstance(i, str) and i in review.sources for i in ids)
            or len(set(ids)) != len(ids) or not review.fresh.intersection(ids)
            or (area == "curiosity") != review.curiosity
            or not all(isinstance(change.get(k), str) and change[k].strip() for k in LIMITS)):
        return False
    old = review.prior.get(area, {})
    if old.get("day", "") >= review.day:
        return False
    fields = {k: trim(change[k], n) for k, n in LIMITS.items()}
    if fields["view"] == old.get("view"):
        return False
    drive = review.drives[key]
    try:
        policy = Policy(vault.vault)
        aside = _aside(vault.vault)
        # Present in source order, independent of which ID the model wrote first.
        sources = [s for k, s in reversed(review.sources.items()) if k in ids]
        if area == "curiosity" and "doc" not in sources[0].ref:
            # A receipt about a different subject is no basis for a view.
            # Require a detail from each observation, even at the price of
            # missing some paraphrases. This cannot establish entailment.
            details = {w for w in _terms(fields["view"]) if len(w) >= 4}
            details -= {"said", "found", "noticed", "observed", "keeps", "still", "only",
                        "already", "also", "again", "actually", "after", "before", "fact"}
            if any(not details.intersection(_terms(s.quote)) for s in sources):
                return False
        subject = old.get("id") or subject_key(fields["question"])
        if (vault.vault != cfg.vault_dir or subject in aside or subject_key(fields["question"]) in aside
                or subject_key(drive) in aside or drive not in review.live_drives()
                or any(policy.blocked(v) for v in [drive, *fields.values()])
                or any(_resolve(cfg, policy, s.ref) != s for s in sources)
                or current(cfg, review.live_drives) != review.prior):
            return False
        item = dict(day=review.day, id=subject, drive=drive,
                    refs=[s.ref for s in sources], **fields)
        used = _consumed(vault.vault)
        used.extend(s.ref["digest"] for s in sources if s.ref["digest"] not in used)
        vault.write_json(STATE, {**review.prior, area: item, "used": used[-48:]})
        return True
    except Exception:
        log.warning("Could not save inquiry", exc_info=True)
        return False
