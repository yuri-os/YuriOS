"""The partner model — `vault/soul/USER.md` (SPEC §2.1).

Her theory of *you*: durable, small, always injected whole (§7.1 block 5).
After each exchange the utility model extracts durable facts as ops against
the *current* USER.md (so it updates rather than duplicates), under a strict
JSON schema. Low-confidence claims are QUARANTINED — kept out of USER.md until
a second turn corroborates. Promotion, not capture, is the trust boundary
(→ ch. 15).

The file is a *living* model, not an append-only log: a new claim that restates
or contradicts one already there replaces it; the relationship phase is one
line that moves; DREAM rewrites the narrative sections from the bullets so
empty "who they seem to be" slots cannot freeze on day one. Preferences about
*her* (how they asked her to be) are copied into a persona delta the mind
queues as a gated PERSONA.md edit — USER.md is the runtime's to write, her
identity is not.

USER.md stays human-readable and human-editable markdown: the user can open
it, fix it, delete from it. It is their file (§4.2).
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path

from yurios.app import vaultgit
from yurios.app.core.untrusted import reading_rules
from yurios.characters.soulfiles import H2_RE, parse_md_text, split_sections
from yurios.kernel.modeljson import closed

QUARANTINE_CONFIDENCE = 0.6   # below this, an op waits for corroboration (§2.1)
UNSCORED_CONFIDENCE = 0.0     # a claim the model returned with NO confidence must
                              # be corroborated before it lands — "unsure" fails
                              # safe, matching the quarantine stance (§2.1). Do NOT
                              # default this high: a missing score is not certainty.
CORROBORATION_OVERLAP = 0.5   # token-overlap that counts as "the same claim again"
KEY_MATCH_OVERLAP = 0.5       # token-overlap that still counts as the same *slot*
                              # when topic keys disagree (paraphrase without a
                              # quoted name). Measured over *content* tokens as a
                              # Jaccard ratio — see `_overlap`, which is the only
                              # thing standing between "merge, don't duplicate"
                              # and silently eating an unrelated bullet.

# Extractor vocabulary. "What helps" and the phase are first-class because the
# live vault froze them as empty headings next to an ever-growing Stable list.
BULLET_SECTIONS = ("Stable", "Ongoing", "Don't forget",
                   "What helps, and what doesn't")
PROSE_SECTIONS = ("Who {{user}} seems to be", "Current relationship phase")
SECTIONS = BULLET_SECTIONS + PROSE_SECTIONS
# Heading matching is on the *normalised* form. We write USER.md ourselves, so
# the file is always spelled canonically — but the *model* names a section in
# its reply, and it types "What helps" or "what helps and what doesn't" as
# readily as the exact heading. An exact-string table dropped those ops.
def _norm_heading(heading: str) -> str:
    text = re.sub(r"\{\{.*?\}\}", " ", str(heading or "").lower())
    return re.sub(r"[^a-z0-9]+", " ", text).strip()


HELPS = "What helps, and what doesn't"
WHO = "Who {{user}} seems to be"
PHASE = "Current relationship phase"
_CANON = {
    "stable": "Stable",
    "ongoing": "Ongoing",
    "don t forget": "Don't forget",
    "dont forget": "Don't forget",
    "what helps": HELPS,
    "what helps and what doesn t": HELPS,
    "what helps and what does not": HELPS,
    "what helps and what doesnt": HELPS,
    "current relationship phase": PHASE,
    "relationship phase": PHASE,
    "who seems to be": WHO,
    "who they seem to be": WHO,
    "who user seems to be": WHO,
    "who the user seems to be": WHO,
}


def canon_section(heading: str) -> str | None:
    """The canonical name for a heading, or None if it is not one of ours."""
    return _CANON.get(_norm_heading(heading))


SECTION_ALIASES = {h: c for h, c in (
    ("Stable", "Stable"), ("Ongoing", "Ongoing"),
    ("Don't forget", "Don't forget"), ("What helps", HELPS),
    (HELPS, HELPS), (PHASE, PHASE),
    ("Who they seem to be", WHO), (WHO, WHO))}
CANONICAL_ORDER = (
    "Who {{user}} seems to be",
    "What helps, and what doesn't",
    "Current relationship phase",
    "Stable",
    "Don't forget",
    "Ongoing",
)
PHASES = ("early", "mid", "late")
PHASE_RANK = {"early": 0, "mid": 1, "late": 2}

#: The extraction prompt, with `{user}` and `{companion}` standing for the
#: labels the transcript really carries — `extract_system` fills them. They
#: were once written in as `you:` and `yuri:`, and a house that sets USER_NAME
#: labels its lines with that name: the prompt then ordered "use ONLY the
#: `you:` lines" of a transcript holding none (SPEC §2.1).
#:
#: "Decide each claim once" is the tie-break, and `{hold}` is the quarantine's
#: own threshold, so an undecided claim lands where a later turn can confirm
#: it. Without it a claim the rules pull both ways on — "I have been assigned
#: to you", in character — sent YuriCore round "durable, or roleplay?" until it
#: repeated itself to the end of its budget: 2 replays in 5 on 14 Dec 2026, and
#: 0 in 10 with it.
EXTRACT_SYSTEM = """\
You maintain a living partner-model file about THE USER (the human).

The transcript has two speakers:
  - the user — lines beginning "{user}:"
  - you, the companion — lines beginning "{companion}:"
In the user's lines, "I" is the user and "you" is you, the companion.

Extract only DURABLE facts THE USER stated, worth remembering across sessions.
This is a revision pass, not a log: if the new claim restates or contradicts a
line already in USER.md, UPDATE or REMOVE that line. Never add a paraphrase.
Before each claim, look for a line in USER.md, in any section, that stops being
true now: they went off it, grew tired of it, want less of it, dropped it or asked
for something else instead. Copy that old line into "was", and write in "text"
only what is true from now on. One more thing they like, or one more detail, ends
nothing: then "was" is "".

Rules:
  - Use ONLY the user's ("{user}:") lines as the source of facts.
  - NEVER record the companion's self-description as a fact about the user. If the
    companion says "My name is Yuri", that is the COMPANION's name, not the user's.
  - Identity (name, job, tastes) → section "Stable".
  - Current situations → section "Ongoing" (update the old one if it moved).
  - Explicit "remember this" → section "Don't forget".
  - How they want to be treated, and how they asked YOU to be (register, devotion,
    initiation, nicknames) → section "What helps, and what doesn't".
  - Set "about_her": true ONLY when the user is asking you to change your
    STANDING CHARACTER — the way you are with them in general: your warmth,
    your formality, your devotion, how forward you are, whether you speak
    first, what you call them. Both tests must pass:
      1. The subject is YOU. A claim about the user — what they like, feel,
         want or are busy with — is never about_her, even with an instruction
         attached ("I like bold imagery, don't be coy about it").
      2. It changes how you generally ARE, not what you do in a situation or
         how you carry out a task. Leave it false for anything shaped like
         "when X, do Y" / "if X, don't Y", and for any working preference —
         how to search, what to check, where to write something down, how
         soon to report back.
    TRUE: "be warmer with me", "stop being so formal", "text me first
    sometimes", "I want you devoted to me", "call me by my name, not 'dear'".
    FALSE: "don't ask if I'm okay", "when I go quiet, don't press", "prefer
    the docs over blogs", "tell me as soon as you find out", "put things under
    the right day".
    When unsure, answer false: this flag queues an edit to your own persona
    for the user to approve, and a wrong one asks them to approve what they
    never asked for. Default false.
  - If the two of them clearly know each other better than the current phase
    line says, include one update to "Current relationship phase" as a single
    line starting with early, mid, or late. Say where they are, not how she
    should act.
  - If the user only asked a question or stated nothing durable about themselves,
    return {"ops": []}.
  - News of their day is not durable: what they cooked, bought, fixed, lost,
    missed or sat through. "Again" does not make it a habit. Return no op for it.
  - Ignore ephemeral chit-chat and roleplay stage directions. Never file fictional
    claims, temporary moods or time-limited requests as personal facts. When a
    preference changes, keep only the current preference. For fiction or a
    transient claim set "scope" to "fiction" or "temporary" and do not file it.
  - Decide each claim once. If you cannot tell whether a claim is durable —
    it may be roleplay, a joke, or true — give it a confidence below {hold} and
    move on: such a claim is held until a later turn bears it out, so a wrong
    guess costs nothing.
  - "text" is the bullet itself. Do not prefix it with "-" or any other marker.

Return JSON, nothing else:
{ "ops": [ { "was": string, "section": "Stable"|"Ongoing"|"Don't forget"|"What helps, and what doesn't"|"Current relationship phase"|"Who they seem to be",
            "text": string, "op": "add"|"update"|"remove", "confidence": 0..1,
            "basis": "stated"|"inferred", "about_her": true|false, "scope": "lasting"|"temporary"|"fiction"|"past" } ] }
Return {"ops": []} if nothing durable was stated.""".replace(
    "{hold}", f"{QUARANTINE_CONFIDENCE:g}")


@dataclass
class Op:
    section: str
    text: str
    op: str = "add"            # add | update | remove
    confidence: float = UNSCORED_CONFIDENCE
    about_her: bool = False    # a direction about who *she* should be, not a
                               # fact about them — the model decides, and it is
                               # what opens the gated PERSONA.md door (§23)
    basis: str = ""
    was: str = ""              # a line of USER.md this one makes untrue, copied
                               # from it, whichever section it sits in


@dataclass
class PersonaDelta:
    """What USER.md learned about how she should *be* — queued as PERSONA.md."""
    lines: list[str]
    phase: str
    reason: str

    def fingerprint(self) -> str:
        blob = "\n".join(self.lines) + "\n" + self.phase
        return hashlib.sha1(blob.encode("utf-8")).hexdigest()[:16]


def _object(raw: str) -> dict:
    """The one JSON object in a reply, or {}. A reply whole but for a closing
    bracket counts: dropped, it took what you had just told her with it."""
    start, end = raw.find("{"), raw.rfind("}")
    if start < 0:
        return {}
    try:
        data = json.loads(raw[start:end + 1])
    except json.JSONDecodeError:
        data = closed(raw[start:])
    return data if isinstance(data, dict) else {}


def _confidence(value: object) -> float:
    """A number, or unscored: `"high"` is not a score, and one odd value must
    not cost the rest of the reply."""
    try:
        return float(value)                                  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return UNSCORED_CONFIDENCE


def parse_ops(raw: str) -> list[Op]:
    """Tolerant parse of the utility model's reply (§6.2: malformed output is
    logged and dropped, never fatal to the turn)."""
    # a reasoning model (qwen3, r1, …) may prepend a <think>…</think> block; the
    # JSON we want is after it. Strip any think block before hunting for the object.
    raw = re.sub(r"<think>.*?</think>", "", raw, flags=re.DOTALL | re.IGNORECASE)
    raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip(), flags=re.MULTILINE)
    data = _object(raw)
    proposed = data.get("ops")
    if not isinstance(proposed, list):
        return []
    ops = []
    for o in proposed:
        if not isinstance(o, dict):
            continue
        if str(o.get("scope", "lasting")).lower() != "lasting" or o.get("roleplay"):
            continue
        section = canon_section(str(o.get("section", "")).strip())
        if section is None:
            continue
        text = scrub(str(o.get("text", "")).strip())
        was = scrub(str(o.get("was") or "").strip())
        if not text and o.get("op") == "remove":
            text = was          # nothing is true in its place: the old line is the claim
        if not text:
            continue
        ops.append(Op(section=section, text=text,
                      op=o.get("op", "add"),
                      # a missing confidence is treated as UNSCORED (fails safe to
                      # the quarantine), never as certainty (§2.1).
                      confidence=_confidence(o.get("confidence")),
                      basis=o["basis"] if o.get("basis") in ("stated", "inferred") else "",
                      was=was,
                      about_her=bool(o.get("about_her", False))))
    return ops


def extract_system(user: str, companion: str) -> str:
    """The extraction prompt for a transcript whose lines are labelled `user:`
    and `companion:` — the very labels, so the rules name lines that exist."""
    return EXTRACT_SYSTEM.replace("{user}", user).replace("{companion}", companion)


async def extract_ops(utility, user_md: str, exchange: str, *,
                      user: str = "you", companion: str = "yuri") -> tuple[str, list[Op]]:
    """One cheap utility-model call per exchange (§6.2 step 3). Returns the raw
    reply *and* the parsed ops so the caller can log both (the raw reply is the
    only faithful record of what the model actually proposed — §2.1).

    `user` and `companion` are the labels `exchange` carries on each line."""
    raw = await utility.complete([
        {"role": "system", "content": reading_rules(
            extract_system(user, companion), exchange)},
        {"role": "user", "content":
            f"Current USER.md:\n\n{user_md}\n\n---\nLast exchange:\n\n{exchange}"},
    ])
    return raw, parse_ops(raw)


# --- topic keys, polarity, chrome --------------------------------------------

# Words that never distinguish one topic from another. Grammar and the two roles
# — no proper nouns. This list used to end "... you your yuri user", which made
# exactly one character's name invisible to the matcher on a host that holds
# every character on the node: Yuri's bullets were compared on their content and
# Noor's were compared on hers plus "noor". Whose name to discount is a fact
# about the caller, so it arrives as `names=` (see `_content_tokens`).
_STOP = frozenset("""
    a an the to of and or is are was be been being for with that this these those
    they their them she her he his him i my me we our you your user
    prefers prefer likes like wants want does did do doing not never always
    really just also currently working on in at from about as it its
    """.split())


def _name_tokens(names) -> frozenset[str]:
    """The speakers' names, lowercased and split, as stop-words for one call."""
    if not names:
        return frozenset()
    return frozenset(w for n in names
                     for w in re.findall(r"[a-z0-9']+", str(n or "").lower()))
_NEG = re.compile(
    r"\b(not|never|don't|doesn't|does not|do not|no longer|hate|hates|"
    r"won't|will not|stop|stopped)\b",
    re.I)
_WORDS = re.compile(r"[\w']+")
_PROVENANCE = re.compile(
    r"\s*\((?:implied by|from|see|source:?|cf\.)[^)]*\)",
    re.I)
_PLACEHOLDER = re.compile(r"^_+\(.*\)_+\s*$")
_PHASE_WORD = re.compile(r"\b(early|mid|late)\b", re.I)
_BULLET_MARKER = re.compile(r"^(?:[-*•]\s+)+")


def scrub(text: str) -> str:
    """Drop extractor provenance, seed placeholders, and any bullet marker the
    model typed into the text itself. Facts, not citations, not markup."""
    text = _PROVENANCE.sub("", text or "").strip()
    text = re.sub(r"\s+", " ", text)
    # the extractor sometimes returns "- Likes dogs." for a bullet section; the
    # renderer adds its own "- ", and two of them is how "- - Likes dogs." got
    # into a live USER.md. Strip every leading marker, not just the first.
    text = _BULLET_MARKER.sub("", text).strip()
    if _PLACEHOLDER.match(text):
        return ""
    return text


def _tokens(s: str) -> set[str]:
    return set(re.findall(r"[a-z0-9']+", s.lower()))


def _content_tokens(s: str, names=()) -> set[str]:
    return _tokens(s) - _STOP - _name_tokens(names)


def _overlap(a: str, b: str, names=()) -> float:
    """Jaccard over *content* tokens — symmetric, and blind to the filler both
    bullets share.

    It must not be containment over `min(len)`: that made every short bullet a
    near-subset of every longer one, so "Likes blue." and "Likes dogs." scored
    0.5 and `_collapse` deleted one of them. A ratio that grows when a bullet is
    short is a ratio that eats the user's file.
    """
    ta, tb = _content_tokens(a, names), _content_tokens(b, names)
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / len(ta | tb)


def topic_key(text: str, names=()) -> str:
    """A stable slot name so 'wants X' and 'does not want X' collide."""
    quoted = re.findall(r"[\"'']([^\"'']+)[\"'']", text)
    if quoted:
        return quoted[0].lower().strip()
    hyph = re.findall(r"[a-z0-9]+(?:-[a-z0-9]+)+", text.lower())
    if hyph:
        return hyph[0]
    words = [w for w in re.findall(r"[a-z0-9']+", text.lower())
             if w not in _STOP and w not in _name_tokens(names) and len(w) > 2]
    words = sorted(set(words), key=lambda w: (-len(w), w))[:3]
    return " ".join(sorted(words))


def polarity(text: str) -> int:
    return -1 if _NEG.search(text or "") else 1


def contradicts(a: str, b: str, names=()) -> bool:
    if not a or not b:
        return False
    if (topic_key(a, names) != topic_key(b, names)
            and _overlap(a, b, names) < KEY_MATCH_OVERLAP):
        return False
    return polarity(a) != polarity(b)


def _containment(a: str, b: str, names=()) -> float:
    ta, tb = _content_tokens(a, names), _content_tokens(b, names)
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / min(len(ta), len(tb))


#: Being asked, out loud, to forget something. Casual idioms ("forget it",
#: "forget that", "forget the rain, ...", "forget dinner, ...") and "don't
#: forget" are not; and it only ever acts beside a `remove` the extractor
#: proposed.
_FORGET_ADDRESSED = (
    r"\b(?:please|can you|could you|would you|will you|you can|you should|"
    r"you to)\s+(?:(?:please|just)\s+)*forget\s+"
    r"(?!(?:about\s+)?(?:it|that|this)\s*(?:$|[.!?,;:]))\w"
)
_FORGET_MEMORY = (
    r"(?:^|[.!?,;:\n]\s*|\b(?:ok(?:ay)?|now|and|just)\s+)(?:(?:please|just)\s+)*"
    r"forget\s+(?:"
    r"what\s+(?:i|we)\s+(?:told|said|mentioned|shared)\b"
    r"|that\s+(?:i|my|we|our)\b"
    r"|(?:about\s+)?(?:my|our)\b"
    r"|(?:everything|anything|all)\s+(?:about|you\s+(?:know|remember)|i\s+told)\b"
    r"|i\s+(?:ever\s+)?(?:told|said|mentioned)\b"
    r")"
)
_FORGET = re.compile(
    rf"{_FORGET_ADDRESSED}|{_FORGET_MEMORY}"
    r"|\bstop remembering\b"
    r"|\b(?:delete|erase|remove|wipe|clear)\b[^.!?\n]{0,60}\b(?:memory|memories|"
    r"what you (?:know|remember))\b", re.I)


def asks_to_forget(message: str) -> bool:
    return bool(_FORGET.search(message or ""))


def restates(text: str, claim: str, names=()) -> bool:
    """Whether `text` says `claim` again in other words: most of the claim's own
    words are in it, and at least two of them. Names are nobody's own words."""
    said, claimed = _content_tokens(text, names), _content_tokens(claim, names)
    shared = len(said & claimed)
    return shared >= 2 and shared / len(claimed) >= 0.6


_NAMED = re.compile(r"(?<=[a-z,;] )[A-Z][\w']+")


def _names_another(a: str, b: str) -> bool:
    """Whether each line names someone or something the other does not. Their own
    name is one slot however it changes."""
    if NAME_RE.search(a) and NAME_RE.search(b):
        return False
    one, other = set(_NAMED.findall(a)), set(_NAMED.findall(b))
    return bool(one - other and other - one)


def same_slot(a: str, b: str, *, loose: bool = False, names=()) -> bool:
    """Do these two bullets occupy the same slot?

    Strict by default, and strict is the important word: this is the predicate
    `_collapse` uses to *delete* a bullet, and it runs over the whole file on
    every turn. "Allergic to peanuts." and "Allergic to cats." share a head word
    and nothing else; so do "Likes blue." and "Likes dogs." No lexical rule can
    tell those apart from "prefers quiet mornings" / "prefers loud mornings now",
    where the shared head word *is* the slot — so the strict path declines to
    guess, and two bullets survive. A duplicate is a wart; a deleted fact is a
    broken promise.

    `loose=True` is for an `update` or `remove` op only, where the model has
    read the current file and said "this line replaces that one". Then the
    assertion is the model's, and finding the line it meant is the job.
    """
    if not a or not b:
        return False
    if not loose and _names_another(a, b):
        return False            # "a cat called Biscuit" went when Gravy came home
    if topic_key(a, names) and topic_key(a, names) == topic_key(b, names):
        return True
    if loose:
        return _containment(a, b, names) >= KEY_MATCH_OVERLAP
    return _overlap(a, b, names) >= KEY_MATCH_OVERLAP


# --- filing: which section a bullet belongs in (the model decides) -----------
#
# This used to be a list of substrings ("yandere", "americano", "hates being
# asked") lifted from one live vault. It scored perfectly against the one
# relationship it was copied from and filed *nothing* for anyone else: a user
# who asked to be flirted with, texted first and never called "dear" produced no
# persona delta at all, because none of her words were on the list. A partner
# model cannot ship with one couple's vocabulary compiled into it, so the model
# that already reads the file reads the bullets too.

LABELS = ("stable", "ongoing", "helps", "learned", "drop")
_LABEL_HOME = {
    "stable": "Stable",
    "ongoing": "Ongoing",
    "helps": "What helps, and what doesn't",
    "learned": "What helps, and what doesn't",
}

CLASSIFY_SYSTEM = """\
You are filing the bullets of a partner-model file about THE USER, and flagging
the ones that are really directions about the COMPANION herself.

Label every numbered bullet with exactly one of:
  "stable"  — a durable fact about the user: name, job, tastes, relationships.
  "ongoing" — a current, temporary situation: what they are busy with right now.
  "helps"   — how the user wants to be TREATED: what to do, or not do, for them.
  "learned" — the user asking the COMPANION to change her STANDING CHARACTER:
              her warmth, her formality, her devotion, how forward she is,
              whether she speaks first, what she calls them. This is the only
              label that changes her personality rather than the user's file.
  "drop"    — pipeline chatter, a citation, an empty placeholder: not a fact.

Judge what the sentence means, not which words it uses.

"helps" and "learned" are both preferences, and telling them apart is the one
judgement here that costs anything. A bullet is "learned" only if both
hold:
  1. The subject is HER, not the user. A bullet that states something about
     the user is "stable" or "helps" even when an instruction is attached —
     "Likes bold imagery, don't be coy about it" is what the USER likes.
  2. It changes how she generally IS, not what she does in a situation or how
     she carries out a task. Anything shaped "when X, do Y" / "if X, don't Y",
     and any working preference — how to search, what to check, where to write
     something down, how soon to report back — is "helps".
"Be warmer with me, less formal", "text me first sometimes", "I want you
devoted to me" and "call me by my name, not 'dear'" are "learned". "Tell me as
soon as you find something out", "prefer the docs over blogs" and "when I go
quiet, don't press" are "helps".

When torn between "helps" and "learned", choose "helps". Both keep the bullet
in the same section; only "learned" also queues an edit to her persona for the
user to approve, so a wrong "learned" asks them to sign off on a change to who
she is that they never asked for.

Return JSON, nothing else:
{ "labels": { "1": "stable", "2": "learned", ... } }
Every bullet number appears exactly once."""


# The judgement is the prompt, so a cached label is only good for the prompt
# that produced it (`store._filing`).
CLASSIFY_FINGERPRINT = hashlib.sha1(
    CLASSIFY_SYSTEM.encode("utf-8")).hexdigest()[:12]


def parse_labels(raw: str, bullets: list[str]) -> dict[str, str]:
    """Tolerant parse of a classify reply into {bullet text: label}.

    Anything unparseable, out of range, or not a known label is simply absent —
    and an absent label means "leave that bullet exactly where it is". A filing
    pass that cannot read its own answer must not refile on a guess.
    """
    raw = re.sub(r"<think>.*?</think>", "", raw or "", flags=re.DOTALL | re.IGNORECASE)
    data = _object(raw)
    labels = data.get("labels")
    if not isinstance(labels, dict):
        return {}
    out: dict[str, str] = {}
    for key, value in labels.items():
        try:
            idx = int(str(key).strip().rstrip("."))
        except ValueError:
            continue
        if not 1 <= idx <= len(bullets):
            continue
        label = str(value).strip().lower()
        if label in LABELS:
            out[bullets[idx - 1]] = label
    return out


async def classify_bullets(utility, bullets: list[str]) -> dict[str, str]:
    """One utility call — DREAM only, never the hot path (§21). Returns
    {bullet text: label}; `{}` when there is no model, which leaves every
    bullet where it already is."""
    if utility is None or not bullets:
        return {}
    numbered = "\n".join(f"{i}. {t}" for i, t in enumerate(bullets, 1))
    raw = await utility.complete([
        {"role": "system", "content": CLASSIFY_SYSTEM},
        {"role": "user", "content": numbered},
    ])
    return parse_labels(raw, bullets)


RESTATE_SYSTEM = """\
You keep a companion character's persona file. It describes who she is, in the
third person and the present tense: "She is shy…", "She loves {{user}}…".

After the file come notes that a note-taker wrote about what {{user}} asked of
her. The notes describe {{user}} ("Wants her to…", "Describes their…") and may
name either of them. Rewrite each note as ONE line for the file's Learned
section: a statement about HER — how she is, what she does — that carries out
what was asked.

Rules:
- Third person, present tense, about her: every line starts with "She".
- Call the user {{user}}, never by name, and never write her name.
- Keep every specific the note gives: a word in quotes, how often, a limit, who
  decides. Add nothing the note does not say. Do not soften it, and do not push
  it further than it goes.
- No talk about the asking: never "asked", "wants her to", "was told",
  "learned", "the user", "the note".
- Match the file's register, not the note's.

Answer with JSON only, one entry per note, numbered to match:
{"lines": {"1": "She …", "2": "She …"}}"""

RESTATE_FINGERPRINT = hashlib.sha1(
    RESTATE_SYSTEM.encode("utf-8")).hexdigest()[:12]
_RESTATED_MAX = 500


def _persona_reference(persona_md: str) -> str:
    """Her persona file as the restatement's style reference: the prose that
    says who she is, without the frontmatter and without the Learned section —
    the lines being restated are the ones that used to sit there raw, and a
    model shown them as the house style writes more of them."""
    _, body = parse_md_text(persona_md or "")
    sections = split_sections(body)
    return "\n\n".join(f"## {heading}\n\n{text.strip()}"
                       for heading, text in sections.items()
                       if heading != LEARNED_HEADING and text.strip())


async def restate_learned(utility, lines: list[str], persona_md: str = ""
                          ) -> dict[str, str]:
    """One utility call — DREAM only, never the hot path (§21). Returns
    {learned line: the same direction as a line about her}; `{}` with no model.

    The learned lines are USER.md bullets, written by a note-taker about the
    user — "Describes their desired level of devotion as 'Yandere-lite'",
    "Wants Yuri to be bold about reaching out". Copied into PERSONA.md as they
    are, they sat in her prompt backbone as notes about somebody else, next to
    prose that says who *she* is. What the file needs is the same direction,
    said of her."""
    if utility is None or not lines:
        return {}
    numbered = "\n".join(f"{i}. {t}" for i, t in enumerate(lines, 1))
    reference = _persona_reference(persona_md)
    prompt = ((f"Her persona file:\n\n{reference}\n\n" if reference else "")
              + f"The notes:\n{numbered}")
    raw = await utility.complete([
        {"role": "system", "content": RESTATE_SYSTEM},
        {"role": "user", "content": prompt},
    ])
    return parse_restated(raw, lines)


def parse_restated(raw: str, lines: list[str]) -> dict[str, str]:
    """Tolerant parse of a restate reply into {learned line: restated line}.

    A line that did not come back as a statement about her — not starting with
    "She", or spilling over several lines, or running long — is absent, and an
    absent line is restated again next night rather than proposed raw."""
    raw = re.sub(r"<think>.*?</think>", "", raw or "", flags=re.DOTALL | re.IGNORECASE)
    data = _object(raw)
    restated = data.get("lines") if isinstance(data, dict) else None
    if not isinstance(restated, dict):
        return {}
    out: dict[str, str] = {}
    for key, value in restated.items():
        try:
            idx = int(str(key).strip().rstrip("."))
        except ValueError:
            continue
        if not 1 <= idx <= len(lines) or not isinstance(value, str):
            continue
        text = value.strip().lstrip("-• ").strip()
        if (text.startswith("She") and "\n" not in text
                and len(text) <= _RESTATED_MAX):
            out[lines[idx - 1]] = text
    return out


def label_of(text: str, labels: dict[str, str], names=()) -> str | None:
    """Look a bullet up in a classification. Exact first, then same-slot: the
    per-turn path labels the *op* text, and `_collapse` may since have rewritten
    that bullet into the wording it merged with."""
    if not labels:
        return None
    if text in labels:
        return labels[text]
    for known, label in labels.items():
        if same_slot(known, text, names=names):
            return label
    return None


# --- parsing / rendering USER.md ---------------------------------------------

def _bullets(body: str) -> list[str]:
    out = []
    for line in (body or "").splitlines():
        if line.lstrip().startswith("- "):
            text = scrub(line.lstrip()[2:].strip())
            if text:
                out.append(text)
    return out


def _collapse(bullets: list[str], names=()) -> list[str]:
    """Later write wins on the same slot; a contradiction replaces, not stacks."""
    kept: list[str] = []
    for text in bullets:
        idx = next((i for i, prev in enumerate(kept)
                    if same_slot(prev, text, names=names)), None)
        if idx is None:
            kept.append(text)
        else:
            kept[idx] = text
    return kept


# Seed/author chrome that is on disk for humans and the partner merger, and is
# not a fact about the user. USER.md is injected every turn (§2.1); YAML,
# the "User model — seed" heading, and empty `_(…)_` slots are not for her.
_USER_SEED_H1 = re.compile(r"^#\s+User model[^\n]*\n+", re.IGNORECASE)
_USER_SEED_NOTE = re.compile(
    r"^\*[^\n]*(fresh card|runtime fills|evolving model)[^\n]*\*\s*\n*",
    re.IGNORECASE | re.MULTILINE)
_USER_PLACEHOLDER = re.compile(r"^_+\(.*\)_+\s*$")


def _sections(body: str) -> dict[str, str]:
    """The empty heading holds any prose before the first section."""
    first = H2_RE.search(body)
    preamble = (body[:first.start()] if first else body).strip()
    sections = {"": preamble} if preamble else {}
    sections.update(split_sections(body))
    return sections


def user_sections(user_md: str) -> dict[str, str]:
    """The same visible profile content for prompt assembly and owner review."""
    _, body = parse_md_text(user_md or "")
    body = _USER_SEED_NOTE.sub("", _USER_SEED_H1.sub("", body, count=1))
    return {h: text for h, text in _sections(body).items()
            if text and not _USER_PLACEHOLDER.match(text)}


def parse_user_md(user_md: str) -> tuple[dict, dict[str, str]]:
    front, body = parse_md_text(user_md or "")
    return front or {}, {canon_section(h) or h: text
                         for h, text in _sections(body).items()}


_YAML_PLAIN = re.compile(r"^[A-Za-z_][A-Za-z0-9_ ./-]*$")
_YAML_NUMBERISH = re.compile(r"^[-+]?(\d[\d_]*\.?[\d_]*|\.\d[\d_]*)([eE][-+]?\d+)?$")
_YAML_RESERVED = frozenset(
    "true false yes no on off y n null none ~".split())


def _yaml_scalar(value) -> str:
    """Render one frontmatter value so `yaml.safe_load` reads it back unchanged.

    The old version interpolated the value raw, so a single colon in it —
    `note: a: colon inside` — produced a file `parse_md_text` could not parse.
    USER.md is read on every turn, and `remember()` swallows the exception, so
    the failure mode was the partner model going quietly read-only forever.
    When in doubt, quote: `json.dumps` emits a valid YAML double-quoted scalar.
    """
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return "null"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, (list, dict)):
        return json.dumps(value)
    text = str(value)
    if (not _YAML_PLAIN.match(text)
            or text != text.strip()
            or text.lower() in _YAML_RESERVED
            or _YAML_NUMBERISH.match(text)):
        return json.dumps(text)
    return text


def render_user_md(front: dict, sections: dict[str, str]) -> str:
    """Canonical order, empty Don't-forget/Ongoing omitted, empty Who/Helps kept
    as headings so the next extract still has a slot to fill."""
    fm = dict(front or {})
    fm.setdefault("soul", "user")
    fm.setdefault("runtime_only", True)
    phase = phase_of(sections.get(PHASE, ""))
    if phase:
        fm["phase"] = phase
    lines = ["---"]
    for key, value in fm.items():
        lines.append(f"{key}: {_yaml_scalar(value)}")
    lines.append("---")
    lines.append("")
    if sections.get(""):
        lines.extend([sections[""], ""])
    seen = {""}
    ordered = list(CANONICAL_ORDER) + [h for h in sections if h not in CANONICAL_ORDER]
    for heading in ordered:
        if heading in seen:
            continue
        seen.add(heading)
        body = (sections.get(heading) or "").strip()
        if heading in ("Don't forget", "Ongoing", "Stable") and not body:
            continue
        lines.append(f"## {heading}")
        lines.append("")
        if body:
            lines.append(body)
            lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def set_phase_line(user_md: str, line: str) -> str:
    """USER.md with its "Current relationship phase" line replaced — the one
    slot a phase-owning block writes (§41.4). Everything else is untouched."""
    front, sections = parse_user_md(user_md)
    sections[PHASE] = " ".join((line or "").split())
    fm = dict(front or {})
    fm.pop("phase", None)          # early/mid/late only; a block's stage is not one
    return render_user_md(fm, sections)


def phase_of(text: str) -> str:
    match = _PHASE_WORD.search(text or "")
    return match.group(1).lower() if match else ""


NAME_RE = re.compile(r"\bname\s*(?:is|:)\s+([A-Z][\w'-]*)", re.I)


def _name_from(sections: dict[str, str]) -> str:
    for text in _bullets(sections.get("Stable", "")):
        match = NAME_RE.search(text)
        if match:
            return match.group(1)
    return _who_name(sections.get("Who {{user}} seems to be", ""))


def _who_name(who: str) -> str:
    match = NAME_RE.search(who or "")
    if match:
        return match.group(1)
    # "Grant. Works late" — a filled Who that leads with the name
    lead = (who or "").strip().split(".", 1)[0].strip()
    if lead and len(lead.split()) <= 3 and lead[0].isupper() and " " not in lead:
        return lead
    return ""


def _who_add_is_a_fact(op: "Op", old_who: str, text: str) -> bool:
    """An `add` to a Who that already says something is one more fact (SPEC §2.1).

    Who is one prose slot and an op replaces it whole, which is right for an
    `update` — the model read the line and rewrote it — and wrong for an `add`,
    which means "and also". Measured on the relationship bench's generic track
    with minimax-m27: "Paramedic; works nights" was filed as an add to Who, then
    "Likes dogs", then "Likes green", and each erased the one before. A Stable
    bullet is where a fact can be merged, contradicted and refiled; the name is
    the one thing Who says that the bullets do not. So an add into an empty Who,
    or one that states a name, still lands there.
    """
    return (op.op == "add" and bool(scrub(old_who).strip())
            and not NAME_RE.search(text))


def _keep_name(old_who: str, new_who: str) -> str:
    """A rewrite of Who that does not mention the name they gave keeps it (SPEC §2.1).

    Who is one prose slot, so an op replaces the whole of it — and the name is
    often the only thing in it ("Name is Sam."). Measured on the relationship
    bench with minimax-m27: in week 4 the extractor filed "interested in the
    balance between an AI's agency and its devotion" into Who, and she did not
    know Sam's name for the remaining ten weeks. A new text that names someone
    is a correction and stands as written.
    """
    name = _who_name(old_who)
    if (not name or NAME_RE.search(new_who)
            or re.search(rf"\b{re.escape(name)}\b", new_who, re.I)):
        return new_who
    return f"{name}. {new_who}"


def infer_phase(sections: dict[str, str], *, days_together: int = 0) -> str:
    """Advance early → mid from evidence. Never auto-promote to late: that is
    the reveal the persona still withholds (ch. 06, ch. 11)."""
    current = phase_of(sections.get("Current relationship phase", "")) or "early"
    if current == "late":
        return "late"
    stable = _bullets(sections.get("Stable", ""))
    helps = _bullets(sections.get("What helps, and what doesn't", ""))
    who = sections.get("Who {{user}} seems to be", "")
    has_name = bool(_name_from(sections)) or bool(re.search(r"\bname is\b", who, re.I))
    evidence = len(stable) + len(helps)
    if has_name or evidence >= 3 or (days_together >= 3 and evidence >= 1):
        return "mid"
    return "early"


#: What each phase line says after its word. Where the two of them are, never
#: how she behaves: "careful courtesy" sat in every character's prompt on every
#: turn and overruled a persona written warm from the first hour. How she is at
#: each phase is her persona's to say; a card's own reveal (Yuri's fear) lives
#: in its PERSONA.md, not here. The seed USER.md (`soul-src/`, the importer)
#: and the stock-arc block carry the same lines, and a test holds them together.
PHASE_LINES = {
    "early": "new to each other; no shared history yet.",
    "mid": "some shared history; she has a picture of them now.",
    "late": "a long shared history; the things that matter most have been said "
            "between them.",
}
#: The mid line when she knows their name.
MID_NAMED = "she knows {name}'s name and the shape of their days."


def _phase_line(phase: str, sections: dict[str, str]) -> str:
    if phase == "late":
        existing = (sections.get("Current relationship phase") or "").strip()
        if existing.lower().startswith("late"):
            return existing
        return f"late — {PHASE_LINES['late']}"
    if phase == "mid":
        name = _name_from(sections)
        if name:
            return f"mid — {MID_NAMED.format(name=name)}"
        return f"mid — {PHASE_LINES['mid']}"
    return f"early — {PHASE_LINES['early']}"


def _who_line(sections: dict[str, str]) -> str:
    """The narrative slot, filled only with what we can say without inventing.

    It used to splice two Stable bullets in behind the name whenever they
    matched an identity cue word, which produced "Priya. I only drink decaf
    after 4pm, this matters to me; Works as a nurse." — the user's own first
    person, semicolon-joined, duplicating the Stable list three lines below it,
    injected whole on every turn. The name is the one thing this slot can state
    that the bullets underneath it do not.
    """
    existing = scrub((sections.get("Who {{user}} seems to be") or "").strip())
    if existing:
        return existing
    name = _name_from(sections)
    return f"{name}." if name else ""


# --- merging ops into USER.md ------------------------------------------------

def _said(text: str) -> str:
    return " ".join(_WORDS.findall(text.casefold()))


def ends(op: Op, line: str) -> bool:
    """Whether `op` says `line` has stopped being true. One that repeats all of
    it says more about the same thing: "jasmine tea and barley tea"."""
    return (op.op != "add" and bool(_said(op.was)) and _said(op.was) == _said(line)
            and not _content_tokens(op.was) <= _content_tokens(op.text))


def _drop_replaced(sections: dict[str, str], op: Op, names=()) -> None:
    """Take out the one line `op` says it makes untrue, wherever it is filed.

    A change of mind rarely lands in the slot it changes: "gone off the water,
    old narrow streets are more my thing" came back as a new Stable line under
    "Loves walks by the water", and the ghost stories they were tired of stayed
    under What helps. No wording rule can see either, and the model that read
    both lines can. It has to quote a line that is there: a claim about one that
    isn't deletes nothing. Nor does an "add": every real change came back as an
    "update", and the one "add" that quoted a line had only set out to compare
    the two. It took "don't tell me to go to sleep" out for good."""
    said = _said(op.was)
    if not said or op.op == "add":
        return
    for heading in BULLET_SECTIONS:
        kept = [b for b in _bullets(sections.get(heading, ""))
                if _said(b) != said]
        if len(kept) != len(_bullets(sections.get(heading, ""))):
            sections[heading] = "\n".join(f"- {b}" for b in kept)
    who = scrub(sections.get(WHO, "").strip())
    if _said(who) == said:
        name = _name_from({WHO: who})
        sections[WHO] = f"{name}." if name else ""


def apply_ops(user_md: str, ops: list[Op], names=(), *,
              phase_owned: bool = False) -> str:
    """Merge, don't blindly append (§2.1): same-slot add becomes update,
    a contradiction replaces, `remove` drops the slot. After the ops, reconcile
    so leftover paraphrases and a frozen early-phase cannot survive the turn."""
    front, sections = parse_user_md(user_md)
    for op in ops:
        heading = canon_section(op.section) or op.section
        text = scrub(op.text)
        if not text and op.op != "remove":
            continue
        if heading == PHASE and phase_owned:
            continue        # a block keeps that line (§41.4); the extractor's
                            # early/mid/late would overwrite its stage
        _drop_replaced(sections, op, names)
        if heading == WHO and _who_add_is_a_fact(op, sections.get(WHO, ""), text):
            heading = "Stable"
        if heading in PROSE_SECTIONS:
            if op.op == "remove":
                sections[heading] = ""
            elif heading == WHO:
                sections[heading] = _keep_name(sections.get(WHO, ""), text)
            else:
                sections[heading] = text
            continue
        bullets = _bullets(sections.get(heading, ""))
        # `update`/`remove` name a line the model read in the current file, so
        # they get the loose matcher to find it. A bare `add` does not, and an
        # add that guesses wrong overwrites a fact nobody asked it to touch.
        loose = op.op in ("update", "remove")
        idx = next((i for i, prev in enumerate(bullets)
                    if same_slot(prev, text, loose=loose, names=names)), None)
        if op.op == "remove":
            if idx is not None:
                bullets.pop(idx)
        elif op.op == "update" or (op.op == "add" and idx is not None):
            if idx is not None:
                bullets[idx] = text
            else:
                bullets.append(text)
        else:  # add, no slot yet
            bullets.append(text)
        sections[heading] = "\n".join(f"- {b}" for b in _collapse(bullets, names))
    return render_user_md(front, _reconcile(sections, names=names,
                                            phase_owned=phase_owned))


def all_bullets(sections: dict[str, str]) -> list[str]:
    """Every bullet in the file, in section order — what a filing pass reads."""
    return [b for h in BULLET_SECTIONS for b in _bullets(sections.get(h, ""))]


def _home_for(heading: str, label: str | None) -> str | None:
    """Where a bullet should sit. `None` label ⇒ leave it alone; `None` return
    ⇒ the model called it chatter and it goes."""
    if label is None:
        return heading
    if label == "drop":
        return None
    if heading == "Don't forget":
        return heading      # they said "remember this". Nothing refiles that.
    return _LABEL_HOME.get(label, heading)


def _reconcile(sections: dict[str, str], *, days_together: int = 0,
               rewrite_who: bool = False,
               classified: dict[str, str] | None = None,
               names=(), phase_owned: bool = False) -> dict[str, str]:
    """Collapse leftover soup, move bullets to the section they belong in,
    and let the phase catch up with the evidence.

    `classified` is the model's filing pass (DREAM). Without it nothing is
    refiled — a per-turn merge trusts the section the extractor already chose
    rather than second-guessing it with no evidence.
    """
    labels = classified or {}
    buckets = {h: _collapse(_bullets(sections.get(h, "")), names)
               for h in BULLET_SECTIONS}
    restack: dict[str, list[str]] = {h: [] for h in BULLET_SECTIONS}
    for heading in BULLET_SECTIONS:
        for text in buckets[heading]:
            home = _home_for(heading, label_of(text, labels, names))
            if home is not None:
                restack[home].append(text)
    for heading in BULLET_SECTIONS:
        restack[heading] = _collapse(restack[heading], names)
        sections[heading] = "\n".join(f"- {b}" for b in restack[heading])

    # scrub(), not strip(): a seeded "_(unknown yet)_" is an empty slot wearing
    # a placeholder, and treating it as filled is how the live vault's Who line
    # stayed unknown for a month.
    if rewrite_who or not scrub((sections.get("Who {{user}} seems to be") or "").strip()):
        who = _who_line(sections)
        if who:
            sections["Who {{user}} seems to be"] = who

    if phase_owned:
        # An enabled block declares `writes: [phase]` (§41.4): the line is its
        # stage, which `infer_phase`'s early/mid/late regex cannot even read.
        return sections
    inferred = infer_phase(sections, days_together=days_together)
    current = phase_of(sections.get("Current relationship phase", "")) or "early"
    if PHASE_RANK[inferred] >= PHASE_RANK[current]:
        sections["Current relationship phase"] = _phase_line(inferred, sections)
    return sections


def compact_user_md(user_md: str, *, days_together: int = 0,
                    classified: dict[str, str] | None = None, names=(),
                    phase_owned: bool = False
                    ) -> tuple[str, PersonaDelta | None]:
    """DREAM rewrite: one bullet per topic, phase from evidence, Who filled
    if it was still an empty slot. `classified` is `classify_bullets()`'s answer
    — without it the bullets stay in the sections they are already in.
    Returns (new markdown, persona delta or None)."""
    front, sections = parse_user_md(user_md)
    sections = _reconcile(sections, days_together=days_together,
                          rewrite_who=True, classified=classified, names=names,
                          phase_owned=phase_owned)
    new_md = render_user_md(front, sections)
    delta = persona_delta_from(sections, classified=classified, names=names)
    return new_md, delta


def persona_delta_from(sections: dict[str, str],
                       classified: dict[str, str] | None = None, names=()
                       ) -> PersonaDelta | None:
    """The What-helps bullets the model called directions about *her*.

    No classification means no delta: silence is the honest answer when nothing
    has read the bullets. Guessing from keywords is what made this feature fire
    for exactly one vocabulary.
    """
    lines = [t for t in _bullets(sections.get("What helps, and what doesn't", ""))
             if label_of(t, classified or {}, names) == "learned"]
    if not lines:
        return None
    phase = phase_of(sections.get("Current relationship phase", "")) or "early"
    return PersonaDelta(lines=lines, phase=phase, reason=persona_reason(lines))


REASON_STAKES = ("Approving makes it part of who she is, "
                 "not just what she knows about you.")
_GIST_SPLIT = re.compile(r"\s*[;—:]\s*|\.\s")
_GIST_CHARS = 72
_GIST_LINES = 3


def _gist(line: str) -> str:
    """The head of one learned bullet — its first clause, trimmed."""
    head = _GIST_SPLIT.split(line.strip(), 1)[0].strip().rstrip(".,")
    if len(head) > _GIST_CHARS:
        head = head[:_GIST_CHARS].rsplit(" ", 1)[0] + "…"
    return head


def persona_reason(lines: list[str]) -> str:
    """The one sentence you read when deciding whether to approve (§23).

    It used to be a constant — "they asked her to become this, and USER.md is
    not PERSONA.md" — which got both halves wrong. "They" is the person reading
    it. And which file the preference is moving between is the plumbing's
    business, not something anyone should have to know to answer "should she
    become this?". The two things that *are* yours: what you asked for, and that
    saying yes changes who she is rather than what she has noticed about you.
    """
    gists = [g for g in (_gist(line) for line in lines) if g]
    if not gists:
        return f"You asked her to change how she is with you. {REASON_STAKES}"
    shown = gists[:_GIST_LINES]
    more = len(gists) - len(shown)
    what = "; ".join(shown) + (f"; and {more} more" if more else "")
    return f"You asked her to change how she is with you: {what}. {REASON_STAKES}"


# --- PERSONA.md coupling (queued, never silent) ------------------------------

LEARNED_HEADING = "Learned"
PERSONA_DELTA_PATH = Path("state") / "persona_delta.json"


def read_persona_delta(vault: Path) -> dict | None:
    path = Path(vault) / PERSONA_DELTA_PATH
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return None


def restated_lines(data: dict) -> dict[str, str]:
    """The restatements a pending delta carries, or {} when they were written
    under a restate prompt that has since changed — a changed prompt is a cold
    cache, the same rule the filing pass keeps."""
    if data.get("restate_rules") != RESTATE_FINGERPRINT:
        return {}
    known = data.get("restated") or {}
    return {k: v for k, v in known.items()
            if isinstance(k, str) and isinstance(v, str)} if isinstance(known, dict) else {}


def write_persona_delta(vault: Path, delta: PersonaDelta, *,
                        merge: bool = False, names=(),
                        restated: dict[str, str] | None = None) -> None:
    """Write the pending PERSONA.md proposal.

    `merge=True` unions onto what is already pending — the per-turn path only
    ever sees this turn's op, so replacing would drop everything the last four
    weeks learned. DREAM's compact has read the whole file and replaces.

    `restated` is DREAM's {learned line: line about her} (`restate_learned`).
    Restatements already on file are kept for the lines still pending; the
    fingerprint is over what PERSONA.md would actually say, so a new
    restatement of the same direction is a new proposal, not a repeat.
    """
    path = Path(vault) / PERSONA_DELTA_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    existing = read_persona_delta(vault) or {}
    known = {**restated_lines(existing), **(restated or {})}
    if merge:
        lines = [str(x) for x in existing.get("lines") or []]
        for line in delta.lines:
            idx = next((i for i, kept in enumerate(lines)
                        if same_slot(line, kept, names=names)), None)
            if idx is None:
                lines.append(line)
            else:
                lines[idx] = line
        # the reason describes the lines, so merging the lines rewrites it
        delta = PersonaDelta(lines=lines, phase=delta.phase,
                             reason=persona_reason(lines))
    known = {line: known[line] for line in delta.lines if line in known}
    fingerprint = PersonaDelta(lines=[known.get(line, line) for line in delta.lines],
                               phase=delta.phase, reason=delta.reason).fingerprint()
    # A rejected or already-queued fingerprint is not rewritten into a nag.
    if existing.get("fingerprint") == fingerprint and existing.get("queued"):
        return
    vaultgit.atomic_write(path, json.dumps({
        "lines": delta.lines,
        "phase": delta.phase,
        "reason": delta.reason,
        "restated": known,
        "restate_rules": RESTATE_FINGERPRINT,
        "fingerprint": fingerprint,
        "queued": False,
        "edit_id": existing.get("edit_id"),
        # Older queued deltas did not retain their approval id. Carry their
        # exact reason so the mind can withdraw that legacy proposal too.
        "superseded_reason": (existing.get("reason") if existing.get("queued")
                              else existing.get("superseded_reason")),
    }, indent=2))


def mark_persona_delta_queued(vault: Path, edit_id: str | None = None) -> None:
    data = read_persona_delta(vault)
    if not data:
        return
    data["queued"] = True
    data["edit_id"] = edit_id
    data.pop("superseded_reason", None)
    vaultgit.atomic_write(Path(vault) / PERSONA_DELTA_PATH,
                          json.dumps(data, indent=2))


def apply_learned_to_persona(persona_md: str, delta: PersonaDelta) -> str:
    """Rewrite PERSONA.md's Learned section and relationship_phase. Keeps every
    other heading: this is a slice, not a new character."""
    front, body = parse_md_text(persona_md or "")
    front = dict(front or {})
    front["relationship_phase"] = delta.phase
    sections = split_sections(body)
    # Preserve the file's title line (everything before the first ##).
    preamble = body
    match = re.search(r"^##\s+", body, re.M)
    if match:
        preamble = body[:match.start()].rstrip()
    sections[LEARNED_HEADING] = "\n".join(f"- {line}" for line in delta.lines)
    parts = [preamble, ""] if preamble else []
    # Keep existing heading order; append Learned if it was missing.
    order = list(sections)
    if LEARNED_HEADING not in order:
        order.append(LEARNED_HEADING)
    for heading in order:
        parts.append(f"## {heading}")
        parts.append("")
        content = (sections.get(heading) or "").strip()
        if content:
            parts.append(content)
            parts.append("")
    fm = ["---"]
    for key, value in front.items():
        fm.append(f"{key}: {_yaml_scalar(value)}")
    fm.append("---")
    fm.append("")
    return "\n".join(fm + parts).rstrip() + "\n"


def learned_already_in_persona(persona_md: str, delta: PersonaDelta) -> bool:
    _, body = parse_md_text(persona_md or "")
    learned = split_sections(body).get(LEARNED_HEADING, "")
    return bool(learned) and all(line in learned for line in delta.lines)


# --- the quarantine (§2.1) ----------------------------------------------------

class Quarantine:
    """Low-confidence claims wait here (state/quarantine.json) until a second
    turn corroborates them; only then are they promoted into USER.md."""

    def __init__(self, path: Path, names=()):
        self.path = Path(path)
        self.names = tuple(names)
        self.items: list[dict] = []
        if self.path.exists():
            try:
                loaded = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                loaded = []
            if isinstance(loaded, list):
                self.items = [item for item in loaded if isinstance(item, dict)]

    def _save(self) -> None:
        vaultgit.atomic_write(self.path, json.dumps(self.items, indent=2))

    def forget(self, selector: str) -> None:
        kept = [q for q in self.items if selector.lower() not in q["text"].lower()]
        if len(kept) != len(self.items):
            self.items = kept
            self._save()

    def triage(self, ops: list[Op]) -> tuple[list[Op], list[Op]]:
        """Split ops into (apply_now, newly_quarantined). An op that matches a
        quarantined claim corroborates it → promote (apply now, clear entry)."""
        apply_now: list[Op] = []
        held: list[Op] = []
        # Only earlier turns can corroborate this one. A removal needs
        # another removal, never a positive claim in the same slot. Legacy
        # entries were all positive (removals used to bypass this check).
        pending = []
        for op in ops:
            removing = op.op == "remove"
            matches = [q for q in self.items
                       if q["section"] == op.section
                       and (same_slot(q["text"], op.text, names=self.names)
                            or _overlap(q["text"], op.text, self.names)
                            >= CORROBORATION_OVERLAP)]
            confirmed = any((q.get("op") == "remove") == removing for q in matches)
            for q in matches:
                self.items.remove(q)
            if confirmed or op.confidence >= QUARANTINE_CONFIDENCE:
                apply_now.append(op)
            else:
                pending.append({"section": op.section, "text": op.text,
                                "confidence": op.confidence, "op": op.op})
                held.append(op)
        self.items.extend(pending)
        self._save()
        return apply_now, held
