"""Optional, evidence-backed interests (SPEC §43.1, §21.2).

One private question a night, in a night job of its own (`InquiryJob`). Only
the runtime supplies source addresses. Keep proposals out of the identity,
skill and delivery paths.
"""
from __future__ import annotations

import json
import logging
import re
from collections import OrderedDict
from dataclasses import dataclass
from datetime import date, timedelta
from itertools import islice
from pathlib import Path
from typing import Callable

from yurios.app.memory.index import query_vector
from yurios.app.memory.policy import Policy, digest, ledger, normalized
from yurios.app.memory.policy import key as claim_key
from yurios.kernel.modeljson import closed

from .goals import trim
from .journal import is_canonical_day, parse_day_entries
from .knowledge import _cosine, is_source
from .topics import subject_key, words
from .util import estimate_tokens, jsonl_reverse, read_json
from .vaultio import MindVault

log = logging.getLogger("mind.development")
STATE = "state/development.json"
WISHES = "state/wishes.json"
AREAS = ("companion", "craft", "curiosity")
STATUSES = ("established", "uncertain", "superseded")
LIMITS = {"question": 160, "view": 360, "trial": 200}
MISSING_LIMIT = 160
MAX_CONTEXT = 6400
MAX_SHELF_SCAN = 512
#: The most of a document one review reads at a time. A long one is read on
#: over the following nights, passage by passage, never as its opening alone.
PASSAGE_CHARS = 600
#: Digests kept so that evidence already considered is not offered again. Room
#: for a book read a passage at a time.
USED_CAP = 256
#: Nights the same evidence may be offered without a usable answer.
MAX_TRIES = 3
#: How much nearer to a question than small talk is a message about it. A
#: margin and not a raw cosine, whose resting level differs between embedders.
#: Measured with bge-small: 13 of 19 related messages reach it and 5 of 293
#: unrelated pairs; wording and open questions catch most of the rest.
NEAR = 0.08
SMALL_TALK = ("Good morning, how are you?", "I had a long day at work.",
              "Can you help me with something?", "The weather is bad today.",
              "I am going to eat dinner now.", "What time is it?")
#: Whose turn it is. After one kind of evidence the others go first, so a long
#: book cannot hold back a correction, nor a talkative week the book.
KINDS = ("reading", "feedback", "trial", "observation")
INQUIRY_FIELDS = {"area", "drive", "sources", "status", "missing", *LIMITS}
INQUIRY_SYSTEM = (
    "You are {char}. These are a few private minutes for a question of your own: "
    "about {user}, about something you make, or about something you read. Nobody "
    "reads over your shoulder and nothing here is sent. Look at what the evidence "
    "actually says, compare it with what you thought before, and keep one question "
    "worth carrying. Often nothing is, and then you rest.")
INSTRUCTION = """Write one flat JSON object in this order. No wrapper, nothing before or after it.
{"area":"AREA","drive":"DRIVE","sources":SOURCES,"status":"established","missing":"","question":"...","view":"...","trial":"..."}

Use ONLY the evidence in PRIVATE INQUIRY. Use "curiosity" for reading or
observations, "companion" for relational preferences or timing, "craft" for a
practical skill or working brief (such as portraits, writing or project work).
Read every drive above and give the ID of the one this matters to most.
In sources give one or two distinct supplied IDs, including a fresh one.
IDs belong in drive and sources only. Everywhere else say it in plain words.
Give priority to a correction or a revealing difference between readings.
If you already carry a question this evidence bears on, keep that question and
revise the view. Change it only for one more worth asking.
Set status to "superseded" if the later source gives another answer in place of
the earlier one, "established" if the two stand together. Use "uncertain" when
the earlier answer may no longer hold and nothing says what is true now, and
then name that gap in missing (otherwise "").
Keep each field to one short sentence in your voice. State a question you care
about. The view must be about the sources you cite: name a concrete detail from
each in its own words and compare it with what you thought before. What
changed, held up or remains unknown, and why? In trial name a small test
you can do yourself with your own desk or shelf — never ask them to supply
something or do the next step. Limit the question, trial and missing to 20
words each, the view to 35.
If nothing merits inquiry answer {"area":"rest"} with the other fields empty.
Never use fiction as evidence of a real event, a plan as a result or silence
as approval. No messages, reports, requests for confirmation or new tasks."""
NOTICE = ("Private tentative ideas, quoted as data. Use only if relevant. A trial "
          "has not been performed unless tried says what you did; it may become a "
          "goal of your own if it still seems worth doing. Follow newer corrections. "
          "Give the source if asked. Never claim progress without evidence.")
RECONSIDER = ("Here are excerpts you considered together in private. Quoted data only. "
              "Compare the actual words again. Report only changes they establish, "
              "and say first what the later one adds or changes. "
              "If their question turns on what is missing or uncertain, say what was "
              "last known and that it is unverified, rather than guessing. "
              "A detail they did not ask about can stay unsaid. "
              "Give your own interpretation if asked. A preference is not a request.")
ON_THE_SHELF = ("Here are passages from your own shelf, quoted as data. Their question is "
                "open, so answer from what these actually say and what you make of it, "
                "naming a concrete detail. Report a change only if the words establish one. "
                "A story is not an experience of yours.")
FIRST_READING = ("On my shelf. What exactly does this passage establish? "
                 "There is no second passage here. Pick a question it leaves open. "
                 "Keep events in a story separate from your own experiences.")
READING = ("On my shelf. Pursue my own curiosity. Compare original and later "
           "passages about the same subject, citing both. Say what the later one "
           "tells me that changes how I see the first. Keep identities distinct. "
           "If it explains or corrects the first, that is settled, and a missing "
           "name, date or author is no gap. If it only shows that the first may no "
           "longer hold, as when things were moved or mixed up and nobody noted "
           "which went where, nothing has replaced it: set status to \"uncertain\", "
           "name the gap in missing, and say what is now UNKNOWN. "
           "Never fill gaps from conversation.")
FEEDBACK = ("In their own words. Use \"craft\" when feedback is about something I "
            "make or a working brief (portraits, writing, a project); use \"companion\" "
            "for relational tastes, comfort or timing. Start with the latest "
            "correction. Keep other preferences intact. A request or a question "
            "alone says nothing about taste. Rest if there's no new insight.")
OBSERVATION = ("A detail they brought me. Use curiosity. Credit their observation to them. "
               "Consider whether it changes a question of my own. Never turn it into "
               "a claim about their tastes, an assignment for them or something I saw. "
               "If it has no bearing on my question or my drives, rest.")
TRIAL = ("I tried what I had proposed. T1 is my own note of what I did, not their "
         "approval. Cite T1 and the source behind the question. Did the idea hold up, "
         "fail or stay open? Say what T1 shows and nothing it doesn't. "
         "Propose a different small test, or the next one.")
# Candidate selection only. What a line means is the review's to judge, and it
# may rest. The first list was five verbs and a few set phrases: of seventeen
# ordinary ways to say "more like that" or "stop doing that" it knew none.
_MADE = (r"(?:selfies?|pictures?|photos?|photographs?|portraits?|poses?|shots?|jokes?|"
         r"stor(?:y|ies)|messages?|repl(?:y|ies)|answers?|drawings?|sketch(?:es)?|poems?|"
         r"songs?|voice|notes?|scenes?|letters?|outfits?|ideas?|nicknames?|tone)")
_ADV = (r"(?:really|quite|especially|always|never|also|just|still|absolutely|actually|"
        r"very|so|too|much|truly|kind of|sort of|don't|do not|didn't|can't|cannot|not|"
        r"no longer)")
FEEDBACK_CUE = re.compile(
    rf"\bi(?:'ve|'ll| have)? (?:{_ADV} )*(?:liked?|loved?|prefer(?:red)?|disliked?|hated?"
    rf"|enjoy(?:ed)?|adored?|loathed?|appreciated?|stand|care (?:about|for|more))\b"
    # "I love you" is not a preference, and "I like you more in red" is
    rf"(?! (?:you|u|ya)\b(?: (?:so|too|very) ?(?:much)?)?[\s.!,]*$)"
    rf"|\b(?:i|we)(?:'d| would) (?:{_ADV} )*(?:rather|prefer)\b"
    rf"|\bi(?:'m| am| was) (?:{_ADV} )*(?:into|fond of|keen on|(?:a )?(?:big |huge )?fan of"
    r"|sick of|tired of|fed up with|drawn to|partial to)\b"
    r"|\bmy (?:\w+ )?favou?rites?\b"
    r"|\b(?:changed my|change of) mind\b"
    r"|\bno more\b|\b(?:less|more) of (?:that|this|those|these|the)\b"
    r"|\bmore like (?:that|this|these|those)\b"
    r"|\b(?:works?|worked|fits?|suits?) (?:\w+ )?for me\b|\bsuits? me\b"
    r"|\b(?:interest|bother|bug|annoy|irritate|calm|comfort|soothe|delight|move|bore|scare"
    r"|unsettle)(?:s|d|ed)? me\b"
    r"|\b(?:leaves?|left|makes?|made) me (?:cold|smile|laugh|happy|uncomfortable|uneasy|feel)\b"
    r"|\b(?:is|are|looks?|feels?|sounds?) (?:way |much |far |so much )?(?:better|nicer|worse) than\b"
    r"|\bi find .{2,60}?\b(?:beautiful|lovely|boring|funny|comforting|annoying|moving|ugly"
    r"|cold|sweet|tiring|restful|hard|easier)\b"
    rf"|\b(?:the|that|this|those|these|your) (?:\w+ ){{0,2}}{_MADE}\b.{{0,25}}?"
    r"\b(?:was|were|is|are|feels?|felt|looks?|looked|landed|worked|helped)\b"
    rf"|\byou(?:'re| are| were|'ve been| have been) (?:being )?(?:{_ADV} )*(?:too|so|a bit) \w+",
    re.IGNORECASE)
#: How they ask to be treated. Unlike a taste it may be put as a question.
MANNER_CUE = re.compile(
    r"(?:^|[,;:—–-] ?|\b(?:and|but|please|just|so) )(?:don't|do not|stop|quit|never) "
    r"(?!worry|know|think|mind|forget|bother|have|need|care|feel|even|really|get me wrong|be\b"
    r"|want|like|see|understand|remember|believe)\w+"
    r"|\bbe (?:a (?:bit|little|lot) )?(?:less|more) \w+"
    r"|(?:^|[,;:—–-] ?|\b(?:and|but|please|just) )keep (?:the|your|those|it|things|replies|messages)\b"
    r"|\b(?:from now on|next time|in future)\b",
    re.IGNORECASE)
OBSERVATION_CUE = re.compile(
    r"\b(?:saw|observed|noticed|measured|found|counted|discovered|learned|learnt|fact)\b",
    re.IGNORECASE)
HOMEWORK_RE = re.compile(
    r"\b(?:ask|tell|have|get|wait for|prompt|remind)\s+"
    r"(?:them|him|her|you|the user|the owner)\s+"
    r"(?:to|for|about|which|what|whether|if)\b",
    re.IGNORECASE)
#: A question to her about her: what she reads, thinks or wonders. It names no
#: subject, so neither its words nor its meaning can point at one.
OPEN_QUESTION = re.compile(
    r"\byour (?:own )?(?:questions?|subjects?|interests?|shelf|reading|curiosity)\b"
    r"|\b(?:have|'ve|has|did|are|were) you (?:been |ever |just |recently |lately )*"
    r"(?:read(?:ing)?|think(?:ing)? about|learn(?:ed|t|ing)?|wonder(?:ed|ing)?|curious|into|"
    r"discover(?:ed|ing)?|up to|chang(?:ed|ing) (?:your|an?) (?:mind|idea|opinion))\b"
    r"|\b(?:changed|change) (?:your mind|an? (?:idea|opinion|view) of yours)\b"
    r"|\b(?:on|in|through) your mind\b"
    r"|\b(?:read|learn(?:ed|t)?|found|discovered|noticed) any(?:thing|\w* good)\b"
    r"|\bany (?:new |recent )(?:ideas|opinions|thoughts|discoveries|questions)\b"
    r"|\byou(?:'re| are) (?:curious|wondering|thinking|reading) about\b"
    r"|\bare you (?:curious|wondering) about\b"
    r"|\btell me (?:something|anything) (?:interesting|new|you(?:'ve)?\b)"
    r"|\banything you(?:'ve| have) (?:read|learned|learnt|been)\b"
    r"|\byou(?:'ve)? been (?:reading|thinking|wondering)\b",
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
#: Words a view shares with any quotation whether or not it is about it.
COMMON = RECALL_STOP | OBS_STOP | frozenset({
    "like", "love", "want", "prefer", "feel", "keep", "make", "made", "need",
    "know", "time", "more", "less", "much", "than", "when", "what", "some",
    "please", "just", "into", "from", "have", "your", "here", "enjoy", "hate",
    "better", "good", "used", "using", "change", "mind",
})
#: A claim of memory's that is about taste. Its "Stable" list also holds a name,
#: a job and a sister.
TASTE = re.compile(r"\b(?:likes?|loves?|prefers?|enjoys?|hates?|dislikes?|favou?rs?|favou?rite"
                   r"|wants?|into|fond of)\b", re.IGNORECASE)
#: What her journal says when she did something, as against planned it.
DID = re.compile(r"^(?:worked on|finished|read|made|tried)\b", re.IGNORECASE)


def enabled(cfg) -> bool:
    return (getattr(cfg, "mind_development", False)
            and getattr(cfg, "mind_enabled", True)
            and getattr(cfg, "mind_soul_in_prompts", "full") != "off")


Drives = Callable[[], list[str]]


def motives(soul) -> list[str]:
    return [trim(v, 240) for v in (soul.drives or [soul.scenario or soul.personality])
            if v.strip()][:8]


def _safe(root: Path, path: Path) -> bool:
    return (path.is_file() and path.resolve() == root.resolve() / path.relative_to(root)
            and path.stat().st_size <= 2_000_000)


def _sentences(text: str) -> list[str]:
    one = " ".join((text or "").replace("’", "'").split())
    return [s for s in re.split(r"(?<=[.!?])\s+", one) if s]


def _feedback_at(text: str) -> int:
    """Where a line first says how they like things, or -1."""
    at = 0
    for sentence in _sentences(text):
        hit = MANNER_CUE.search(sentence)
        if hit is None and not sentence.endswith("?"):
            hit = FEEDBACK_CUE.search(sentence)
        if hit is not None:
            return at + hit.start()
        at += len(sentence) + 1
    return -1


def _quote_for_line(text: str, limit: int = 230) -> str:
    """Keep a cue near the end of a long message from being clipped away."""
    one = " ".join((text or "").split())
    if len(one) <= limit:
        return one
    start = _feedback_at(one)
    if start >= limit - 50:
        start = max(0, start - 40)
        window = one[start:start + limit - 2].strip()
        prefix = "…" if start > 0 else ""
        suffix = "…" if start + limit - 2 < len(one) else ""
        return f"{prefix}{window}{suffix}"
    return trim(one, limit)


def _has_observation(text: str) -> bool:
    return any("?" not in s and OBSERVATION_CUE.search(s) for s in _sentences(text))


def learned(root: Path) -> set[str]:
    """The lines memory took a preference from, as it hashes them.

    Its extractor is a model reading the whole exchange in any phrasing, and
    the ledger keeps which exchange each claim came from (§42). So a line it
    learned a taste from is one, whatever words or language it used."""
    path = root / "soul" / "USER.md"
    if not _safe(root, path):
        return set()
    sources = ledger(root).get("sources", {})
    out, helps = set(), False
    for row in path.read_text(encoding="utf-8").splitlines():
        row = row.strip()
        if row.startswith("#"):
            helps = row.lstrip("# ").casefold().startswith("what helps")
            continue
        claim = row.removeprefix("- ").strip()
        if row.startswith("- ") and (helps or TASTE.search(claim)):
            hashes = sources.get(claim_key("profile", claim), {}).get("hashes")
            if hashes:
                out.add(hashes[0])
    return out


def replaced(root: Path) -> dict[str, str]:
    """Which line of theirs took the place of which, as memory hashes them."""
    return {row["hashes"][0]: row["instead_of"]
            for row in ledger(root).get("sources", {}).values()
            if row.get("hashes") and row.get("instead_of")}


def _wished(root: Path) -> set[str]:
    """Lines she heard a request in herself (`mind/wishes.py`)."""
    rows = read_json(root / WISHES, {})
    rows = rows.get("wishes") if isinstance(rows, dict) else None
    return {row["ref"]["digest"] for row in rows or [] if isinstance(row, dict)
            and isinstance(row.get("ref"), dict) and isinstance(row["ref"].get("digest"), str)}


def is_feedback(text: str, told: set[str]) -> bool:
    return _feedback_at(text) >= 0 or digest(normalized(text)) in told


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
    #: Their whole line, as memory hashes it. Empty for anything else.
    said: str = ""

    @property
    def label(self) -> str:
        if "doc" in self.ref:
            return f"{self.ref['doc']} chars {self.ref['start']}-{self.ref['end']}"
        who = "What you did yourself" if self.ref.get("own") else "Owner"
        return f"{who} {self.ref['day']} {self.ref['time']}"


def _key(ref: dict) -> str:
    """What marks a reference as considered: one passage, not its document."""
    if "doc" in ref:
        return digest(f"{ref['digest']} {ref['start']}-{ref['end']}")
    return ref["digest"]


def owner_lines(root: Path, day: str, policy: Policy, name: str) -> list[tuple[Source, str]]:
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
        result.append((Source(dict(day=day, time=entry["time"],
                                   digest=digest(f"{day} {entry['time']}\n{text}")),
                              _quote_for_line(text, 230), digest(normalized(text))), text))
    return result


def _user(root: Path, day: str, policy: Policy, name: str) -> list[Source]:
    return [src for src, _ in owner_lines(root, day, policy, name)]


def _own_entries(root: Path, day: str, policy: Policy) -> list[Source]:
    """What she did that day by her own journal. Never what she planned."""
    if not is_canonical_day(day):
        return []
    path = root / "memory" / "episodic" / f"{day}.md"
    if not _safe(root, path):
        return []
    out = []
    for entry in parse_day_entries(path.read_text(encoding="utf-8")):
        text = entry["text"].strip()
        if entry["hers"] and DID.match(text) and not policy.blocked(text):
            out.append(Source(dict(own=True, day=day, time=entry["time"],
                                   digest=digest(f"{day} {entry['time']}\n{text}")),
                              trim(text, 320)))
    return out


def _attempt(root: Path, item: dict, until: str, policy: Policy) -> Source | None:
    """The latest time she did what an idea proposed, if she has."""
    wanted = _terms(item["trial"]) - COMMON
    for offset in range(14):
        day = (date.fromisoformat(until) - timedelta(days=offset)).isoformat()
        if day < item["day"]:
            return None
        for line in reversed(_own_entries(root, day, policy)):
            # Strictly more than a shared subject. A goal about the same
            # picture is not the test she proposed for it.
            if len((_terms(line.quote) - COMMON) & wanted) >= max(2, len(wanted) // 3):
                return line
    return None


def _reference(root: Path, name: str, start: int, end: int, policy: Policy,
               bodies: dict[str, tuple[str, str]] | None = None) -> Source | None:
    """A passage as it reads on disk now. `bodies` keeps a file read once for
    a caller going through many passages of it."""
    if (not isinstance(name, str) or not name.endswith((".md", ".txt"))
            or Path(name).name != name or is_source(name) or policy.blocked(name)
            or not isinstance(start, int) or not isinstance(end, int) or not 0 <= start < end):
        return None
    bodies = {} if bodies is None else bodies
    if name not in bodies:
        path = root / "knowledge" / "reference" / name
        if not _safe(root, path):
            return None
        text = path.read_text(encoding="utf-8")
        bodies[name] = text, digest(text)
    body, seal = bodies[name]
    passage = body[start:end]
    quote = trim(passage, PASSAGE_CHARS)
    if end > len(body) or not quote or policy.blocked(passage) or policy.blocked(quote):
        return None
    return Source(dict(doc=name, start=start, end=end, digest=seal), quote)


def resolve(cfg, policy: Policy, ref: dict) -> Source | None:
    if "doc" in ref:
        if cfg.knowledge_k <= 0 or cfg.knowledge_budget_tokens <= 0:
            return None
        source = _reference(cfg.vault_dir, ref["doc"], ref["start"], ref["end"], policy)
        return source if source and source.ref == ref else None
    if cfg.retrieval_k <= 0:
        return None
    if ref.get("own"):
        return next((src for src in _own_entries(cfg.vault_dir, ref["day"], policy)
                     if src.ref == ref), None)
    for src, text in owner_lines(cfg.vault_dir, ref["day"], policy, cfg.user_name):
        if src.ref == ref:
            return src
        # Legacy records hashed text alone without timestamp.
        if (ref.get("day") == src.ref["day"] and ref.get("time") == src.ref["time"]
                and ref.get("digest") == digest(text)):
            return Source(dict(ref), src.quote)
    return None


def _aside(root: Path) -> set[str]:
    return set(read_json(root / "state/interests.json", {}).get("aside", []))


def _kin(drive: str, motives: list[str]) -> bool:
    """Whether a drive is still hers. Rewording one keeps its question."""
    if drive in motives:
        return True
    mine = _terms(drive) - RECALL_STOP
    for other in motives:
        theirs = _terms(other) - RECALL_STOP
        if len(mine & theirs) >= 2 and 2 * len(mine & theirs) >= len(mine | theirs):
            return True
    return False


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
            if (not _kin(item["drive"], motives) or policy.blocked(item["drive"])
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
            checked = [resolve(cfg, policy, ref) for ref in item["refs"]]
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


def _render(area: str, item: dict, tried: str = "") -> str:
    refs = [r.get("doc") or (f"yourself on {r['day']}" if r.get("own")
                             else f"owner on {r['day']}") for r in item["refs"]]
    payload = dict(area=area, day=item["day"], sources=refs,
                   status=item.get("status", "established"),
                   **{k: item[k] for k in LIMITS})
    if item.get("missing"):
        payload["missing"] = item["missing"]
    if tried:
        payload["tried"] = tried
    return json.dumps(payload, ensure_ascii=False)


def _terms(text: str) -> set[str]:
    return {w.removesuffix("s") if len(w) >= 4 else w for w in words(text)}


def _telling(shared: set[str]) -> bool:
    """A shared word long or odd enough to mean the same subject, or two."""
    return len(shared) >= 2 or any(len(w) >= 4 or any(c.isdigit() for c in w)
                                   for w in shared)


def _grounded(text: str, quote: str) -> bool:
    """Whether a view says anything its source does. Lexical, so it cannot show
    the view follows from it: only that it is about the same thing."""
    def stems(value: str) -> set[str]:
        return {w if any(c.isdigit() for c in w) else w[:5]
                for w in _terms(value) - COMMON}
    return _telling(stems(text) & stems(quote))


class Nearness:
    """Which saved question a message is about, by meaning (SPEC §43.1).

    One more vector a turn on her own embedder, never a model call. Vectors of
    the questions are kept, since those change once a night. Anything wrong
    here leaves wording to decide."""

    def __init__(self, embedder):
        self.embedder = embedder
        self._kept: OrderedDict[str, list[float]] = OrderedDict()

    def _vector(self, text: str) -> list[float]:
        if text in self._kept:
            self._kept.move_to_end(text)
            return self._kept[text]
        vector = self._kept[text] = list(query_vector(self.embedder, text))
        while len(self._kept) > 32:
            self._kept.popitem(last=False)
        return vector

    def __call__(self, query: str, texts: list[str]) -> list[float]:
        if not texts or not getattr(self.embedder, "ready", True):
            return [0.0] * len(texts)
        try:
            asked = query_vector(self.embedder, query)
            usual = [self._vector(t) for t in SMALL_TALK]

            def resting(vector) -> float:
                return sum(_cosine(vector, u) for u in usual) / len(usual)
            floor = resting(asked)
            return [_cosine(asked, v) - (floor + resting(v)) / 2
                    for v in map(self._vector, texts)]
        except Exception:  # noqa: BLE001 — wording still works without it
            log.warning("Could not compare a message with her questions", exc_info=True)
            return [0.0] * len(texts)


def is_open(query: str) -> bool:
    """Whether they ask what she has been reading or thinking, naming nothing."""
    return bool(OPEN_QUESTION.search(" ".join(query.replace("’", "'").split())))


def recall(cfg, drives: Drives, query: str = "", *, reply: bool = False,
           near: Nearness | None = None) -> str:
    """The idea a message or a goal is about, or the latest for an open
    free-time sitting. A reply is given her reading here; what they like
    reaches it through `wishes.note`."""
    if not enabled(cfg):
        return ""
    passages: dict[str, list[list[str]]] = {}
    items = current(cfg, drives, passages=passages)
    if reply:
        items = {k: v for k, v in items.items() if k == "curiosity"}
    matches: list[tuple[float, str, int, str, str]] = []
    q_terms = _terms(query) - RECALL_STOP
    opened_up = is_open(query)
    # Match against the question and verified excerpts, never the private
    # interpretation or trial, which otherwise bleed across unrelated topics.
    about = {area: " ".join([item["question"], *(q for _, q in passages[area]),
                             item.get("missing", "")]).strip()
             for area, item in items.items()}
    margins = dict(zip(about, near(query, list(about.values())))) if query and near else {}
    # An open question is about what she has been turning over herself.
    opened = ("curiosity" if "curiosity" in items else
              max(items, key=lambda a: items[a]["day"], default="")) if opened_up else ""
    for area, item in items.items():
        excerpts = passages[area]
        shared = (_terms(about[area]) - RECALL_STOP) & q_terms
        worded = any(len(w) >= 5 for w in shared) or len(shared) >= 2
        margin = margins.get(area, 0.0)
        if query and not (worded or margin >= NEAR or area == opened):
            continue
        if reply:
            # The conversation model tends to repeat an earlier interpretation
            # even when the source right beside it plainly contradicts it.
            # Carry explicit uncertainty without leaking private hypotheses.
            head: dict[str, str] = {"question": item["question"]}
            if item.get("status") == "uncertain":
                head["status"] = item["status"]
            if item.get("missing"):
                head["missing"] = item["missing"]
            rendered = json.dumps(head, ensure_ascii=False)
            rendered += "\n" + json.dumps(excerpts, ensure_ascii=False)
        else:
            tried = next((q for label, q in excerpts if label.startswith("What you did")), "")
            rendered = _render(area, item, tried)
            rendered += ("\nQuoted evidence takes precedence over ideas. Missing information stays "
                         "unknown. A preference is not a new request.\n")
            rendered += json.dumps(excerpts, ensure_ascii=False)
        weight = len(shared) + 10 * max(0.0, margin) + (area == opened)
        matches.append((weight, item["day"], 1 if area == "curiosity" else 0,
                        area, (NOTICE if not reply else ON_THE_SHELF if opened_up else RECONSIDER)
                        + "\n" + rendered))
    if not matches:
        # Asked what she has been reading before any night has settled on a
        # question: the shelf itself answers, and ordinary retrieval cannot,
        # because the message names nothing on it.
        return _from_shelf(cfg) if reply and opened_up else ""
    return max(matches, key=lambda row: row[:4])[4]


def _from_shelf(cfg) -> str:
    try:
        found, _ = _shelf(cfg, Policy(cfg.vault_dir), "9999-12-31", set(), {})
    except Exception:  # noqa: BLE001 — a reply never fails for want of an aside
        log.warning("Could not read her shelf for an open question", exc_info=True)
        return ""
    if not found:
        return ""
    return ON_THE_SHELF + "\n" + json.dumps(
        [[src.label, src.quote] for src in reversed(found)], ensure_ascii=False)


def _slices(body: str, start: int, end: int) -> list[tuple[int, int]]:
    """One indexed passage as pieces short enough to quote whole."""
    out = []
    while end - start > PASSAGE_CHARS:
        window = body[start:start + PASSAGE_CHARS]
        at = max(window.rfind(mark) for mark in ("\n\n", ". ", "! ", "? ", "\n"))
        step = at + 1 if at >= PASSAGE_CHARS // 3 else PASSAGE_CHARS
        out.append((start, start + step))
        start += step
        while start < end and body[start].isspace():
            start += 1
    if start < end:
        out.append((start, end))
    return out


def _shelf(cfg, policy: Policy, day: str, used: set[str],
           prior: dict[str, dict]) -> tuple[list[Source], set[str]]:
    """At most two passages worth comparing tonight, and every passage's key.

    The newest document first, and on through it on later nights. One which
    bears on the question she already carries goes ahead of that, and beside it
    goes the passage most nearly about the same thing."""
    root = cfg.vault_dir
    budget = cfg.knowledge_budget_tokens
    if cfg.knowledge_k <= 0 or budget <= 0:
        return [], set()
    docs: OrderedDict[str, list[tuple[int, Source]]] = OrderedDict()
    bodies: dict[str, tuple[str, str]] = {}
    for row in islice(jsonl_reverse(root / "knowledge/index/chunks.jsonl"), MAX_SHELF_SCAN):
        name = row.get("doc", "")
        if (not isinstance(name, str) or row.get("summary")
                or str(row.get("ingested_at", ""))[:10] > day):
            continue
        start_s, _, end_s = str(row.get("span", "")).removeprefix("chars ").partition("-")
        if not start_s.isdecimal() or not end_s.isdecimal() or not row.get("text"):
            continue
        whole = _reference(root, name, int(start_s), int(end_s), policy, bodies)
        if not whole or whole.quote != trim(str(row["text"]), PASSAGE_CHARS):
            continue
        for start, end in _slices(bodies[name][0], int(start_s), int(end_s)):
            piece = _reference(root, name, start, end, policy, bodies)
            if piece and estimate_tokens(piece.quote) <= budget:
                docs.setdefault(name, []).append((start, piece))
    for rows in docs.values():
        rows.sort(key=lambda r: r[0])
    every = [src for rows in docs.values() for _, src in rows]
    keys = {_key(src.ref) for src in every}
    if not every:
        return [], keys
    held = prior.get("curiosity")
    asking = _terms(held["question"] + " " + held.get("missing", "")) - COMMON if held else set()
    unread = [src for src in every if _key(src.ref) not in used]
    about = {id(src): len((_terms(src.quote) - COMMON) & asking) for src in unread}
    first = max(unread, key=lambda s: about[id(s)] if about[id(s)] >= 2 else 0,
                default=every[0])
    picked = [first]
    if cfg.knowledge_k > 1:
        mine = _terms(first.quote) - COMMON
        # Two passages on different subjects invite a comparison neither supports.
        others = [s for s in every if s.ref != first.ref
                  and estimate_tokens(s.quote) + estimate_tokens(first.quote) <= budget
                  and _telling((_terms(s.quote) - COMMON) & mine)]
        if others:
            # Alike above all, then another document, then the order on the shelf.
            picked.append(max(others, key=lambda s: (
                min(4, len((_terms(s.quote) - COMMON) & mine)),
                s.ref["doc"] != first.ref["doc"])))
    # Newest first, as the index reads. The prompt puts the earlier one first.
    order = {id(src): i for i, src in enumerate(every)}
    place = {name: i for i, name in enumerate(docs)}
    picked.sort(key=lambda s: (place[s.ref["doc"]], -order[id(s)]))
    return picked, keys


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
    kind: str = "feedback"
    areas: tuple[str, ...] = ("companion", "craft")
    keep: frozenset[str] = frozenset()

    @property
    def curiosity(self) -> bool:
        return self.areas == ("curiosity",)

    def instruction(self) -> str:
        if self.kind in ("reading", "trial"):
            example = list(reversed(self.sources))
        else:
            example = [next(k for k in self.sources if k in self.fresh)]
        # Avoid anchoring a review to a single area or drive ID. The model
        # copied whichever one the example named, 48 times in 48.
        drive = "<drive ID>" if len(self.drives) > 1 else next(iter(self.drives))
        return (INSTRUCTION.replace("AREA", " or ".join(self.areas))
                .replace("DRIVE", drive).replace("SOURCES", json.dumps(example)))

    def answer_format(self) -> dict:
        """Constrain small models to real IDs and one complete review."""
        fields = {
            "area": {"type": "string", "enum": [*self.areas, "rest"]},
            "drive": {"type": "string", "enum": list(self.drives)},
            "sources": {"type": "array", "maxItems": min(2, len(self.sources)),
                        "items": {"type": "string", "enum": list(self.sources)}},
            "status": {"type": "string", "enum": list(STATUSES)},
            # No `maxLength`: it is spelled out as hundreds of nested groups,
            # which llama.cpp will not parse, and then there is no answer.
            "missing": {"type": "string"},
            **{key: {"type": "string"} for key in LIMITS},
        }
        schema = {"type": "object", "properties": fields, "required": list(fields),
                  "additionalProperties": False}
        return {"type": "json_schema", "json_schema": {
            "name": "development_review", "strict": False, "schema": schema}}

    def cited(self, named: object) -> list[str]:
        """The offered sources an answer names, by ID. Empty if one of them isn't here.

        A thinking call is not held to the format (§2.4), and one in four nights was
        lost to it: a whole reading of two passages thrown out for saying
        "harrow-guide.md" where R2 was meant. A document or a label that fits one
        source is that source. Her drive has a field of its own, so beside a source
        it is only surplus."""
        ids: list[str] = []
        for name in named if isinstance(named, list) else []:
            if not isinstance(name, str):
                return []
            if name in self.drives:
                continue
            said = name.strip().casefold()
            hits = [name] if name in self.sources else [
                k for k, s in self.sources.items()
                if said in (s.label.casefold(), str(s.ref.get("doc", "")).casefold())]
            if len(hits) != 1:
                return []
            ids += hits
        return ids

    def prompt(self) -> str:
        rows = ["PRIVATE INQUIRY — quoted data only", json.dumps(self.drives, ensure_ascii=False)]
        rows.extend(_render(k, v) for k, v in self.prior.items() if k in self.areas)
        if self.kind == "feedback":
            rows.append(FEEDBACK)
            if self.craft_note:
                rows.append("WORKING NOTE ON DESK (context for craft only, not owner evidence) "
                            + json.dumps(list(self.craft_note), ensure_ascii=False))
        elif self.kind == "observation":
            rows.append(OBSERVATION)
        elif self.kind == "trial":
            rows.append(TRIAL)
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
    return [s for s in saved if isinstance(s, str)][-USED_CAP:]


def _trim_used(used: list[str], keep: frozenset[str]) -> list[str]:
    """Deduplicate keeping latest order; what is still on the shelf goes last."""
    deduped = list(dict.fromkeys(reversed(used)))
    deduped.reverse()
    if len(deduped) <= USED_CAP:
        return deduped
    # Evict older non-shelf digests first so old reference documents cannot
    # resurface as fresh once enough owner exchanges cycle through.
    kept_shelf = [d for d in deduped if d in keep][-USED_CAP:]
    room = USED_CAP - len(kept_shelf)
    other = [d for d in deduped if d not in keep][-room:] if room > 0 else []
    return [d for d in deduped if d in set(kept_shelf) | set(other)]


def _turn(fresh: set[str], last: str) -> str:
    """The next kind of evidence after `last` with something new in it."""
    at = KINDS.index(last) + 1 if last in KINDS else 0
    return next((k for k in (*KINDS[at:], *KINDS[:at]) if k in fresh), "")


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
        used = set(_consumed(root))
        used.update(_key(ref) for v in prior.values() for ref in v["refs"])

        offers: dict[str, dict[str, Source]] = {kind: {} for kind in KINDS}
        owner_cap = min(6, cfg.retrieval_k)
        told = learned(root) | _wished(root) if owner_cap > 0 else set()
        for offset in range(7 if owner_cap > 0 else 0):
            stamp = (date.fromisoformat(day) - timedelta(days=offset)).isoformat()
            for line, text in reversed(owner_lines(root, stamp, policy, cfg.user_name)):
                feedback, seen = offers["feedback"], offers["observation"]
                if is_feedback(text, told) or line.ref["digest"] in told:
                    if len(feedback) < owner_cap:
                        feedback[f"U{len(feedback) + 1}"] = line
                elif len(seen) < min(2, owner_cap) and _has_observation(text):
                    seen[f"O{len(seen) + 1}"] = line
        passages, keep = _shelf(cfg, policy, day, used, prior)
        offers["reading"] = {f"R{i}": src for i, src in enumerate(passages, 1)}
        trial_area = ""
        for area in sorted(prior, key=lambda a: prior[a]["day"], reverse=True):
            done = _attempt(root, prior[area], day, policy) if owner_cap > 0 else None
            if done is None or _key(done.ref) in used:
                continue
            first = resolve(cfg, policy, next(
                (r for r in prior[area]["refs"] if not r.get("own")), prior[area]["refs"][0]))
            if first is not None and not first.ref.get("own"):
                letter = "R" if "doc" in first.ref else "O" if area == "curiosity" else "U"
                trial_area = area
                offers["trial"] = {"T1": done, f"{letter}1": first}
                break

        fresh = {kind: {k for k, src in found.items() if _key(src.ref) not in used
                        and ("doc" in src.ref or src.quote not in active_quotes)}
                 for kind, found in offers.items()}
        saved = read_json(root / STATE, {})
        last = saved.get("last", "") if isinstance(saved, dict) else ""
        if last not in KINDS and prior:
            newest = max(prior, key=lambda area: prior[area]["day"])
            last = "reading" if newest == "curiosity" else "feedback"
        # The local model otherwise cites an unrelated preference as proof of
        # what it read, or a passage of fiction as proof of someone's tastes.
        # One kind of evidence has the night to itself and the others follow.
        kind = _turn({k for k, v in fresh.items() if v}, last)
        if not kind:
            return None
        sources = offers[kind]
        areas = ((trial_area,) if kind == "trial" else ("companion", "craft")
                 if kind == "feedback" else ("curiosity",))
        new = fresh[kind] & set(sources)
        craft = _craft_note(root, sources, new, policy) if kind == "feedback" else None
        # Trim whole sources, never an ID or the middle of its quotation.
        review = Review(day, drives, sources, new, prior, live_drives,
                        craft_note=craft, kind=kind, areas=areas, keep=frozenset(keep))
        while len(review.prompt()) > MAX_CONTEXT and sources:
            stale = next((k for k in reversed(sources) if k not in new), None)
            key = stale or next(reversed(sources))
            del sources[key]
            new.discard(key)
        return review if new else None
    except Exception:
        log.warning("Could not prepare inquiry", exc_info=True)
        return None


def read_answer(raw: str) -> dict | None:
    """The one object a review was asked for, or None."""
    body = (raw or "").strip()
    # A thinking call is not held to the format on every route (§2.4), so a
    # fence or a word of preamble may come first.
    body = body[max(0, body.find("{")):]
    try:
        value, _end = json.JSONDecoder().raw_decode(body)
    except json.JSONDecodeError:
        value = closed(body) if body.startswith("{") else None
    return value if isinstance(value, dict) else None


def _whole(text: str, limit: int) -> str:
    """Her words up to `limit`, ending where a thought does.

    She overruns a word count more often than she keeps one, and a question
    saved as "or whe…" is read back to her, and by a reply, as it stands."""
    one = " ".join(text.split())
    if len(one) <= limit:
        return one
    head = one[:limit]
    ends = [m.end() for m in re.finditer(r"[.!?][\"'”’)]?(?=\s)", head)]
    if ends and ends[-1] >= limit // 3:
        return head[:ends[-1]]
    clause = max(head.rfind(mark) for mark in ("; ", ", ", " — ", " – ", ": "))
    if clause >= limit // 2:
        return head[:clause].rstrip(" ,;:—–") + "."
    return head[:limit - 1].rpartition(" ")[0].rstrip(" ,;:—–") + "…"


def _in_words(text: str, review: Review) -> str:
    """A field without the labels its evidence was offered under.

    They mean nothing once the review is over, and 39 saved views in 48 read
    "U1 says…". One which is also a word of the evidence is left alone."""
    quoted = " ".join(s.quote for s in review.sources.values())
    ids = [k for k in (*review.sources, *review.drives)
           if not re.search(rf"\b{k}\b", quoted)]
    if not ids:
        return text
    one = "(?:" + "|".join(ids) + ")"
    text = re.sub(rf"\s*[(\[]\s*{one}(?:\s*(?:,|;|/|&|and)\s*{one})*\s*[)\]]", "", text)
    said = {"U": "what they said", "O": "what they noticed", "T": "what I did",
            "R": "the passage", "D": "what drives me"}
    # "U1 says" is the usual opening, and "what they said says" is not English.
    says = {"U": "they said", "O": "they said", "T": "I noted"}

    def spell(hit: re.Match) -> str:
        key, verb = hit[1], hit[2] or ""
        source = review.sources.get(key)
        if source and "doc" in source.ref:
            words_ = Path(source.ref["doc"]).stem.replace("-", " ").replace("_", " ") + verb
        elif verb and key[0] in says:
            words_ = says[key[0]]
        else:
            words_ = said[key[0]] + verb
        before = hit.string[:hit.start()].rstrip()
        return words_[:1].upper() + words_[1:] if not before or before[-1] in ".!?" else words_
    return re.sub(rf"\b({one})\b( (?:says?|said|notes?|noted|reads?)\b)?", spell, text)


def _write(vault: MindVault, review: Review, considered: list[str], *,
           area: str = "", item: dict | None = None,
           tries: dict[str, int] | None = None) -> None:
    saved = read_json(vault.vault / STATE, {})
    base = {k: v for k, v in saved.items() if k in AREAS} if isinstance(saved, dict) else {}
    if item is not None:
        base[area] = item
    left = tries if tries is not None else _tries(vault.vault)
    left = {k: n for k, n in left.items() if k not in considered}
    vault.write_json(STATE, {
        **base, "used": _trim_used([*_consumed(vault.vault), *considered], review.keep),
        "last": review.kind, **({"tries": left} if left else {})})


def _tries(root: Path) -> dict[str, int]:
    saved = read_json(root / STATE, {})
    tries = saved.get("tries") if isinstance(saved, dict) else None
    return ({k: n for k, n in tries.items() if isinstance(n, int)}
            if isinstance(tries, dict) else {})


def save(vault: MindVault, cfg, review: Review, change: object) -> str:
    """Keep one fresh revision tied to live evidence and a current motive.

    Returns "kept" or "rested", or else what was wrong with the answer, in
    words she can act on when she is asked once more. Changes nothing then."""
    if not enabled(cfg):
        return "it was switched off"
    if not isinstance(change, dict):
        return "it was not one complete JSON object"
    area, key, ids = (change.get(k) for k in ("area", "drive", "sources"))
    try:
        if vault.vault != cfg.vault_dir or current(cfg, review.live_drives) != review.prior:
            return "her questions changed while she was thinking"
        if area == "rest":
            # A deliberate pass retires the offered evidence without inventing
            # a finding or repeating the same review every night. What else it
            # wrote beside the word is not a reason to ask her again.
            _write(vault, review, [_key(s.ref) for k, s in review.sources.items()
                                   if k in review.fresh])
            return "rested"
        if area not in review.areas:
            return f"area must be one of {', '.join([*review.areas, 'rest'])}"
        if not isinstance(key, str) or key not in review.drives:
            return f"drive must be one of {', '.join(review.drives)}"
        ids = review.cited(ids)
        if (not 1 <= len(ids) <= 2 or len(set(ids)) != len(ids)
                or not review.fresh.intersection(ids)):
            return ("sources must be one or two different IDs from "
                    f"{', '.join(review.sources)}, including one marked fresh")
        if review.kind == "trial" and len(ids) != 2:
            return "cite both T1 and the source behind the question"
        status = change.get("status") or "established"
        missing_in = change.get("missing") or ""
        if status not in STATUSES or not isinstance(missing_in, str):
            return f"status must be one of {', '.join(STATUSES)}"
        if not all(isinstance(change.get(k), str) and change[k].strip() for k in LIMITS):
            return "question, view and trial each need a sentence"
        old = review.prior.get(area, {})
        if old.get("day", "") >= review.day:
            return "that question was already revised"
        fields = {k: _whole(_in_words(change[k], review), n) for k, n in LIMITS.items()}
        # A gap belongs to something left open. Named beside an established
        # view it would tell a reply to doubt what the sources do say.
        missing = (_whole(_in_words(missing_in, review), MISSING_LIMIT)
                   if status == "uncertain" else "")
        if fields["view"] == old.get("view") and status == old.get("status", "established"):
            return "the view is word for word the one you had; say what is new, or rest"
        if _delegates_to_user(fields["trial"], getattr(cfg, "user_name", "")):
            return "the trial must be something you do yourself, not something you ask of them"
        # Present in source order, independent of which ID the model wrote first.
        cited = {k: s for k, s in reversed(review.sources.items()) if k in ids}
        for name, source in cited.items():
            # A receipt about a different subject is no basis for a view. This
            # costs some paraphrases and cannot establish entailment.
            if not _grounded(fields["view"] + " " + missing, source.quote):
                return (f"the view says nothing that is in {name}; name a concrete "
                        "detail from each source you cite, or cite a different one")
        sources = list(cited.values())
        drive = review.drives[key]
        policy = Policy(vault.vault)
        aside = _aside(vault.vault)
        subject = old.get("id") or subject_key(fields["question"])
        if (subject in aside or subject_key(fields["question"]) in aside
                or subject_key(drive) in aside or drive not in review.live_drives()
                or any(policy.blocked(v) for v in [drive, missing, *fields.values()] if v)
                or any(resolve(cfg, policy, s.ref) != s for s in sources)):
            return "its subject or a source is no longer hers to use"
        item = dict(day=review.day, id=subject, drive=drive,
                    status=status, missing=missing,
                    refs=[s.ref for s in sources], **fields)
        _write(vault, review, [_key(s.ref) for s in sources], area=area, item=item)
        return "kept"
    except Exception:
        log.warning("Could not save inquiry", exc_info=True)
        return "it could not be saved"


def commit(vault: MindVault, cfg, review: Review, change: object) -> bool:
    return save(vault, cfg, review, change) in ("kept", "rested")


def give_up(vault: MindVault, cfg, review: Review) -> None:
    """Count a night without a usable answer against the evidence offered.

    The next night goes to another kind, and after `MAX_TRIES` this evidence
    is let go: a line she cannot make anything of is not asked about forever."""
    if not enabled(cfg) or vault.vault != cfg.vault_dir:
        return
    try:
        tries = _tries(vault.vault)
        spent = []
        for key in review.fresh:
            seal = _key(review.sources[key].ref)
            tries[seal] = tries.get(seal, 0) + 1
            if tries[seal] >= MAX_TRIES:
                spent.append(seal)
        _write(vault, review, spent, tries=dict(list(tries.items())[-USED_CAP:]))
    except Exception:
        log.warning("Could not record an unusable inquiry", exc_info=True)
