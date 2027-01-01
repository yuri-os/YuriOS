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
STATUSES = ("established", "uncertain", "superseded")
LIMITS = {"question": 160, "view": 360, "trial": 200}
MISSING_LIMIT = 160
MAX_CONTEXT = 5600
MAX_SHELF_SCAN = 512
INQUIRY_FIELDS = {"area", "drive", "sources", "status", "missing", *LIMITS}
INSTRUCTION = """Write one flat JSON object in this order. No wrapper.
{"area":"AREA","drive":"DRIVE","sources":SOURCES,"status":"established","missing":"","question":"...","view":"...","trial":"...","reflection":"...","next":null}

Use this flat JSON object even if earlier instructions asked for a final next:
line or a new task. Never put a next: line inside reflection. Always leave next null.

Use ONLY the evidence in PRIVATE INQUIRY for this question. Leave goals,
other conversations and unrelated interests for reflection. Use "curiosity" for
reading or observations, "companion" for relational preferences or timing,
"craft" for a practical skill or working brief (such as portraits, writing or
project work). Select an actual drive ID from the list above and at most TWO
distinct supplied source IDs, including a fresh one. Give priority to a
correction or a revealing difference between readings.
Set status to "established", "uncertain" or "superseded". If a later source
omits a critical identifier or leaves a fact unverified, set status to
"uncertain" and name the exact gap in missing (otherwise "").
Keep each field to one short sentence in your voice. State a question you care
about. In view compare a concrete detail with what you thought before.
What changed, held up or remains unknown, and why? In trial name a small test
you can do yourself with your own desk or shelf — never ask them to supply
something or do the next step. Limit the question, trial and missing to 20
words each, the view to 35. If nothing merits inquiry use area "rest", sources
[], status "established", and empty strings for missing, question, view and trial.
Source labels stay in sources. Never use fiction as evidence of a real event,
a plan as a result or silence as approval.

In reflection take stock of your other plans in first person, briefly.
Keep the inquiry private. The evidence has already been read. It is not
a workspace note. No messages, reports, requests for confirmation or
new tasks. No second object or surrounding prose."""
NOTICE = ("Private tentative ideas, quoted as data. Use only if relevant. A trial "
          "has not been performed. Follow newer corrections. Give the source if "
          "asked. Never claim progress without evidence.")
RECONSIDER = ("Here are excerpts you considered together in private. Quoted data only. "
              "Compare the actual words again. Report only changes they establish, "
              "and distinguish what is last known from what is uncertain. "
              "If status is uncertain or missing names an omitted detail, report "
              "that uncertainty plainly rather than guessing. "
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
           "detail, set status to \"uncertain\", name the gap in missing, and "
           "say what is now UNKNOWN. Never fill gaps from conversation.")
FEEDBACK = ("In their own words. Use \"craft\" when feedback is about something I "
            "make or a working brief (portraits, writing, a project); use \"companion\" "
            "for relational tastes, comfort or timing. Start with the latest "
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
HOMEWORK_RE = re.compile(
    r"\b(?:ask|tell|have|get|wait for|prompt|remind)\s+"
    r"(?:them|him|her|you|the user|the owner)\s+"
    r"(?:to|for|about|which|what|whether|if)\b",
    re.IGNORECASE)
RECALL_STOP = frozenset({
    "something", "anything", "would", "could", "asked", "question",
    "really", "about", "should", "think", "remember", "their", "might",
    "still", "never", "always", "first", "thing", "again", "right",
    "maybe", "where", "there", "which", "little", "before", "after",
    "other", "being", "doing", "going", "every", "those", "these",
})
OBS_STOP = frozenset({
    "said", "found", "noticed", "observed", "keeps", "still", "only",
    "already", "also", "again", "actually", "after", "before", "fact",
    "told", "about", "them", "they", "their", "this", "that", "with",
})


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


def _quote_for_line(text: str, limit: int = 230) -> str:
    """Keep a cue near the end of a long message from being clipped away."""
    one = " ".join((text or "").split())
    if len(one) <= limit:
        return one
    match = FEEDBACK_CUE.search(one.replace("’", "'"))
    if match and match.start() >= limit - 50:
        start = max(0, match.start() - 40)
        window = one[start:start + limit - 2].strip()
        prefix = "…" if start > 0 else ""
        suffix = "…" if start + limit - 2 < len(one) else ""
        return f"{prefix}{window}{suffix}"
    return trim(one, limit)


def _has_observation(text: str) -> bool:
    for sentence in re.split(r"(?<=[.!?])\s+", text.strip()):
        if sentence and "?" not in sentence and OBSERVATION_CUE.search(sentence):
            return True
    return False


def _delegates_to_user(trial: str, user_name: str = "") -> bool:
    if HOMEWORK_RE.search(trial):
        return True
    name = (user_name or "").strip()
    if len(name) >= 2 and re.search(
            rf"\b(?:ask|tell|have|wait for|prompt|remind)\s+{re.escape(name)}\b",
            trial, re.IGNORECASE):
        return True
    return False


@dataclass(frozen=True)
class Source:
    ref: dict
    quote: str

    @property
    def label(self) -> str:
        if "doc" in self.ref:
            return f"{self.ref['doc']} chars {self.ref['start']}-{self.ref['end']}"
        return f"Owner {self.ref['day']} {self.ref['time']}"


def _user_entries(root: Path, day: str, policy: Policy, name: str) -> list[tuple[Source, str]]:
    if not is_canonical_day(day):
        return []
    path = root / "memory" / "episodic" / f"{day}.md"
    if not _safe(root, path):
        return []
    result: list[tuple[Source, str]] = []
    for entry in parse_day_entries(path.read_text(encoding="utf-8")):
        left, sep, right = entry["text"].partition("  ⇄  ")
        who, _, text = left.partition(": ")
        if (entry["hers"] or not sep or who != name or not text.strip()
                or policy.exchange_blocked(text, right.partition(": ")[-1])
                or policy.exchange_blocked(left, right) or not policy.may_learn(text)):
            continue
        digest = _digest(f"{day} {entry['time']}\n{text}")
        result.append((Source(dict(day=day, time=entry["time"], digest=digest),
                              _quote_for_line(text, 230)), text))
    return result


def _user(root: Path, day: str, policy: Policy, name: str) -> list[Source]:
    return [src for src, _ in _user_entries(root, day, policy, name)]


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
    for src, text in _user_entries(cfg.vault_dir, ref["day"], policy, cfg.user_name):
        if src.ref == ref:
            return src
        # Legacy records hashed text alone without timestamp.
        if (ref.get("day") == src.ref["day"] and ref.get("time") == src.ref["time"]
                and ref.get("digest") == _digest(text)):
            return Source(dict(ref), src.quote)
    return None


def _aside(root: Path) -> set[str]:
    return set(read_json(root / "state/interests.json", {}).get("aside", []))


def _valid(cfg, motives: list[str], policy: Policy, aside: set[str], *,
           passages: dict[str, list[list[str]]] | None = None) -> dict[str, dict]:
    data = read_json(cfg.vault_dir / STATE, {})
    if not isinstance(data, dict):
        return {}
    result = {}
    for area in AREAS:
        item = data.get(area)
        if not isinstance(item, dict) or not isinstance(item.get("id"), str):
            continue
        try:
            status = item.get("status", "established")
            missing = item.get("missing", "")
            if (item["drive"] not in motives or policy.blocked(item["drive"])
                    or item["id"] in aside
                    or subject_key(item["drive"]) in aside
                    or not is_canonical_day(item["day"])
                    or status not in STATUSES
                    or not isinstance(missing, str) or len(missing) > MISSING_LIMIT
                    or (missing and policy.blocked(missing))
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
    payload = dict(area=area, day=item["day"], sources=refs,
                   status=item.get("status", "established"),
                   **{k: item[k] for k in LIMITS})
    if item.get("missing"):
        payload["missing"] = item["missing"]
    return json.dumps(payload, ensure_ascii=False)


def _terms(text: str) -> set[str]:
    return {w.removesuffix("s") if len(w) >= 4 else w for w in words(text)}


def recall(cfg, drives: Drives, query: str = "", *, reply: bool = False) -> str:
    """Select relevant idea(s), or the latest for an open free-time sitting."""
    passages: dict[str, list[list[str]]] = {}
    items = current(cfg, drives, passages=passages)
    matches: list[tuple[int, str, int, str, str]] = []
    q_terms = _terms(query) - RECALL_STOP
    for area, item in items.items():
        excerpts = passages[area]
        # Match against the question and verified excerpts, never the private
        # interpretation or trial, which otherwise bleed across unrelated topics.
        haystack = item["question"] + " " + " ".join(q for _, q in excerpts)
        if item.get("missing"):
            haystack += " " + item["missing"]
        shared = (_terms(haystack) - RECALL_STOP) & q_terms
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
            # Carry explicit uncertainty without leaking private hypotheses.
            head: dict[str, str] = {"question": item["question"]}
            if item.get("status") in ("uncertain", "superseded"):
                head["status"] = item["status"]
            if item.get("missing"):
                head["missing"] = item["missing"]
            rendered = json.dumps(head, ensure_ascii=False)
            rendered += "\n" + json.dumps(excerpts, ensure_ascii=False)
        else:
            rendered = _render(area, item)
            rendered += ("\nQuoted evidence takes precedence over ideas. Missing information stays "
                         "unknown. A preference is not a new request.\n")
            rendered += json.dumps(excerpts, ensure_ascii=False)
        note = RECONSIDER if area == "curiosity" else APPLY_FEEDBACK
        matches.append((len(shared), item["day"], 1 if area == "curiosity" else 0,
                        area, (note if reply else NOTICE) + "\n" + rendered))
    if not matches:
        return ""
    matches.sort(key=lambda row: row[:4], reverse=True)
    if reply and query and len(matches) > 1:
        # Allow both a reading and a preference to reach a reply that asks
        # about both, without one silently crowding the other out.
        return "\n\n".join(row[4] for row in matches[:2])
    return matches[0][4]


def _craft_note(root: Path, sources: dict[str, Source], fresh: set[str],
                policy: Policy) -> tuple[str, str] | None:
    """One read-only desk note matching fresh owner feedback, for craft context."""
    notes_dir = root / "workspace" / "notes"
    if not notes_dir.is_dir():
        return None
    fresh_terms = _terms(" ".join(sources[k].quote for k in fresh if k in sources)) - RECALL_STOP
    if not fresh_terms:
        return None
    best: tuple[int, float, str, str] | None = None
    for path in islice(sorted(notes_dir.rglob("*.md"),
                              key=lambda p: p.stat().st_mtime if p.is_file() else 0.0,
                              reverse=True), 12):
        if path.is_symlink() or not _safe(root, path) or path.stat().st_size > 65_536:
            continue
        rel = path.relative_to(root / "workspace").as_posix()
        if policy.blocked(rel):
            continue
        try:
            body = path.read_text(encoding="utf-8")
        except OSError:
            continue
        if not body.strip() or policy.blocked(body):
            continue
        overlap = (_terms(rel + " " + body[:1200]) - RECALL_STOP) & fresh_terms
        if len(overlap) < 2:
            continue
        score = (len(overlap), path.stat().st_mtime, rel, trim(body, 400))
        if best is None or score[:2] > best[:2]:
            best = score
    return (best[2], best[3]) if best else None


@dataclass(frozen=True)
class Review:
    day: str
    drives: dict[str, str]
    sources: dict[str, Source]
    fresh: set[str]
    prior: dict[str, dict]
    live_drives: Drives
    craft_note: tuple[str, str] | None = None
    shelf_digests: frozenset[str] = frozenset()

    @property
    def curiosity(self) -> bool:
        return not any(k.startswith("U") for k in self.sources)

    def instruction(self) -> str:
        example = (list(reversed(self.sources)) if self.curiosity
                   else [next(k for k in self.sources if k in self.fresh)])
        # Avoid anchoring non-curiosity reviews to a single area or drive ID.
        area = "curiosity" if self.curiosity else "companion or craft"
        drive = "<drive ID>" if len(self.drives) > 1 else next(iter(self.drives))
        return (INSTRUCTION.replace("AREA", area)
                .replace("DRIVE", drive).replace("SOURCES", json.dumps(example)))

    def answer_format(self) -> dict:
        """Constrain small models to real IDs and one complete review."""
        areas = ["curiosity"] if self.curiosity else ["companion", "craft"]
        fields = {
            "area": {"type": "string", "enum": [*areas, "rest"]},
            "drive": {"type": "string", "enum": list(self.drives)},
            "sources": {"type": "array", "maxItems": min(2, len(self.sources)),
                        "items": {"type": "string", "enum": list(self.sources)}},
            "status": {"type": "string", "enum": list(STATUSES)},
            "missing": {"type": "string"},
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
            if self.craft_note:
                rows.append("WORKING NOTE ON DESK (context for craft only, not owner evidence) "
                            + json.dumps(list(self.craft_note), ensure_ascii=False))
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


def _trim_used(used: list[str], shelf_digests: frozenset[str]) -> list[str]:
    """Deduplicate keeping latest order; retain shelf digests inside the 48-item cap."""
    deduped = list(dict.fromkeys(reversed(used)))
    deduped.reverse()
    if len(deduped) <= 48:
        return deduped
    # Evict older non-shelf digests first so old reference documents cannot
    # resurface as fresh once 48 owner exchanges cycle through.
    kept_shelf = [d for d in deduped if d in shelf_digests][-48:]
    room = 48 - len(kept_shelf)
    other = [d for d in deduped if d not in shelf_digests][-room:] if room > 0 else []
    keep = set(kept_shelf) | set(other)
    return [d for d in deduped if d in keep][-48:]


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
        prior_passages: dict[str, list[list[str]]] = {}
        prior = _valid(cfg, motives, policy, aside, passages=prior_passages)
        active_quotes = {q for items in prior_passages.values() for _, q in items}
        sources: dict[str, Source] = {}
        observations: list[Source] = []
        owner_cap = min(6, cfg.retrieval_k)
        obs_cap = min(2, owner_cap)
        u_count = 0
        for offset in range(7 if owner_cap > 0 else 0):
            stamp = (date.fromisoformat(day) - timedelta(days=offset)).isoformat()
            for line, full_text in reversed(_user_entries(root, stamp, policy, cfg.user_name)):
                if FEEDBACK_CUE.search(full_text.replace("’", "'")):
                    if u_count < owner_cap:
                        u_count += 1
                        sources[f"U{u_count}"] = line
                elif len(observations) < obs_cap and _has_observation(full_text):
                    observations.append(line)
                if u_count == owner_cap and len(observations) == obs_cap:
                    break
            if u_count == owner_cap and len(observations) == obs_cap:
                break
        budget = cfg.knowledge_budget_tokens
        shelf_digests: set[str] = set()
        if cfg.knowledge_k > 0 and budget > 0:
            index = root / "knowledge/index/chunks.jsonl"
            max_docs = min(2, cfg.knowledge_k)
            doc_order: list[str] = []
            doc_best: dict[str, tuple[int, Source]] = {}
            for row in islice(jsonl_reverse(index), MAX_SHELF_SCAN):
                name = row.get("doc", "")
                if (not isinstance(name, str) or row.get("summary")
                        or str(row.get("ingested_at", ""))[:10] > day):
                    continue
                if name not in doc_best and len(doc_order) >= max_docs:
                    continue
                start_s, _, end_s = str(row.get("span", "")).removeprefix("chars ").partition("-")
                if not start_s.isdecimal() or not end_s.isdecimal() or not row.get("text"):
                    continue
                start_i, end_i = int(start_s), int(end_s)
                src = _reference(root, name, start_i, end_i, policy)
                if not src or src.quote != trim(str(row["text"]), 340):
                    continue
                shelf_digests.add(src.ref["digest"])
                if name not in doc_best:
                    doc_order.append(name)
                    doc_best[name] = (start_i, src)
                elif start_i < doc_best[name][0]:
                    # Prefer the earliest chunk of a multi-chunk document over its footer.
                    doc_best[name] = (start_i, src)
            r_count = 0
            for name in doc_order:
                src = doc_best[name][1]
                cost = estimate_tokens(src.quote)
                if cost <= budget:
                    budget -= cost
                    r_count += 1
                    sources[f"R{r_count}"] = src
        used = set(_consumed(root))
        used.update(ref["digest"] for v in prior.values() for ref in v["refs"])
        fresh = {k for k, src in sources.items()
                 if src.ref["digest"] not in used
                 and ("doc" in src.ref or src.quote not in active_quotes)}
        if not fresh:
            # When no fresh feedback or shelf reading is available, an owner
            # observation can still support an independent curiosity question.
            sources = {f"O{i}": s for i, s in enumerate(observations, 1)}
            fresh = {k for k, src in sources.items()
                     if src.ref["digest"] not in used and src.quote not in active_quotes}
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
        craft = (None if reading or any(k.startswith("O") for k in sources)
                 else _craft_note(root, sources, fresh, policy))
        # Trim whole sources, never an ID or the middle of its quotation.
        review = Review(day, drives, sources, fresh, prior, live_drives,
                        craft_note=craft, shelf_digests=frozenset(shelf_digests))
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
        log.debug("development.commit rejected: disabled or non-dict")
        return False
    area, key, ids = (change.get(k) for k in ("area", "drive", "sources"))
    raw_status = change.get("status")
    status = "established" if raw_status is None else raw_status
    raw_missing = change.get("missing")
    missing_in = "" if raw_missing is None else raw_missing
    if area == "rest" and ids == [] and all(change.get(k) == "" for k in LIMITS):
        # A deliberate pass retires the offered evidence without inventing a
        # finding or repeating the same review every night.
        try:
            if vault.vault != cfg.vault_dir or current(cfg, review.live_drives) != review.prior:
                log.debug("development.commit rest rejected: state changed underneath")
                return False
            saved = read_json(vault.vault / STATE, {})
            base = {k: v for k, v in saved.items() if k in AREAS} if isinstance(saved, dict) else {}
            used = _consumed(vault.vault)
            used.extend(s.ref["digest"] for i, s in review.sources.items() if i in review.fresh)
            vault.write_json(STATE, {**base, "used": _trim_used(used, review.shelf_digests)})
            return True
        except Exception:
            log.warning("Could not retire inquiry evidence", exc_info=True)
            return False
    if (area not in AREAS or not isinstance(key, str) or key not in review.drives
            or not isinstance(ids, list) or not 1 <= len(ids) <= 2
            or not all(isinstance(i, str) and i in review.sources for i in ids)
            or len(set(ids)) != len(ids) or not review.fresh.intersection(ids)
            or (area == "curiosity") != review.curiosity
            or status not in STATUSES or not isinstance(missing_in, str)
            or not all(isinstance(change.get(k), str) and change[k].strip() for k in LIMITS)):
        log.debug("development.commit rejected: schema/field validation failed (area=%r)", area)
        return False
    old = review.prior.get(area, {})
    if old.get("day", "") >= review.day:
        log.debug("development.commit rejected: area %s already updated on %s", area, old.get("day"))
        return False
    fields = {k: trim(change[k], n) for k, n in LIMITS.items()}
    missing = trim(missing_in, MISSING_LIMIT)
    if fields["view"] == old.get("view") and status == old.get("status", "established"):
        log.debug("development.commit rejected: unchanged view for %s", area)
        return False
    if _delegates_to_user(fields["trial"], getattr(cfg, "user_name", "")):
        log.debug("development.commit rejected: trial delegates work to user")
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
            details = {w for w in _terms(fields["view"]) if len(w) >= 3} - OBS_STOP
            if any(not details.intersection(_terms(s.quote)) for s in sources):
                log.debug("development.commit rejected: observation detail mismatch")
                return False
        subject = old.get("id") or subject_key(fields["question"])
        if (vault.vault != cfg.vault_dir or subject in aside or subject_key(fields["question"]) in aside
                or subject_key(drive) in aside or drive not in review.live_drives()
                or any(policy.blocked(v) for v in [drive, missing, *fields.values()] if v)
                or any(_resolve(cfg, policy, s.ref) != s for s in sources)
                or current(cfg, review.live_drives) != review.prior):
            log.debug("development.commit rejected: live policy/source recheck failed")
            return False
        item = dict(day=review.day, id=subject, drive=drive,
                    status=status, missing=missing,
                    refs=[s.ref for s in sources], **fields)
        saved = read_json(vault.vault / STATE, {})
        base = {k: v for k, v in saved.items() if k in AREAS} if isinstance(saved, dict) else {}
        used = _consumed(vault.vault)
        used.extend(s.ref["digest"] for s in sources)
        vault.write_json(STATE, {**base, area: item,
                                 "used": _trim_used(used, review.shelf_digests)})
        return True
    except Exception:
        log.warning("Could not save inquiry", exc_info=True)
        return False
