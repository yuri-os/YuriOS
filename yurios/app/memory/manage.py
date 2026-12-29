"""The owner view of one live store, independent of the autonomous loop (SPEC §42)."""
from __future__ import annotations

import datetime as dt
import json
import logging
import re

from yurios.app import vaultgit
from yurios.app.memory import governance, partner, policy as gov
from yurios.app.memory.store import FileMemoryStore
from yurios.characters.soulfiles import FRONTMATTER_RE

log = logging.getLogger(__name__)


class Changed(Exception):
    """A stale preview is never permission to change today's record."""


def _kind(section: str) -> str:
    return {partner.PHASE: "Relationship", "Ongoing": "Situation",
            partner.HELPS: "Preference", "Don't forget": "Preference",
            "Stable": "Profile"}.get(section, "Observation")


def _rows(store: FileMemoryStore, data: dict, session: str):
    policy = gov.Policy(store.vault)
    seen = set()
    for section, text in governance.profile(store.read_user_md()):
        if policy.claim_blocked(text):
            continue
        if section == partner.PHASE and store.phase_owned():
            # Visibility and approval are owned by the block panel.
            continue
        uid = gov.key("profile", text)
        if uid in seen:
            continue
        seen.add(uid)
        source = data["sources"].get(uid, {})
        yield dict(id=source.get("claim", uid), text=text, section=section,
                   kind=source.get("kind", _kind(section)),
                   group="active", origin="profile", date=source.get("date", ""),
                   author="You" if source.get("owner") else
                   "Inferred from chat" if source.get("basis") == "inferred" else
                   "Stated in chat" if source.get("basis") == "stated" else
                   "From chat" if source.get("hashes") else "Profile",
                   source=source)
    for _, day, text in gov.facts(gov.read(store.facts_path)):
        uid = gov.key("fact", text)
        if uid in seen or policy.claim_blocked(text):
            continue
        seen.add(uid)
        yield dict(id=uid, text=text, group="active", origin="fact", kind="Observation",
                   date=day, author="Journal summary" if day else "Saved fact", source={})
    for row in store.directives(session):
        yield dict(**row, group="temporary", kind="Request", origin="directive", author="You")
    for event in reversed(data["history"]):
        fiction = event["action"] == "fiction"
        yield dict(id=event["id"], group="fiction" if fiction else "history",
                   kind=event["action"], origin="history", date=event["date"],
                   text=event["old"] if fiction else "", author="You", source=event)
    for i, literal in enumerate(store.tombstones()):
        yield dict(id=gov.key("legacy", str(i) + literal), group="history", kind="forget",
                   origin="history", date="", text="", author="Earlier decision",
                   source={"old": literal})


def _snapshot(store: FileMemoryStore, session: str):
    data = gov.ledger(store.vault)
    rows = list(_rows(store, data, session))
    revision = gov.digest(json.dumps([rows, store.read_user_md(), gov.read(store.facts_path)],
                                     sort_keys=True))
    return data, rows, revision


def _public(row):
    return {k: v for k, v in row.items() if k not in ("session", "source")}


def view(store: FileMemoryStore, session: str, uid: str = "") -> dict:
    with vaultgit.file_lock(store.user_md_path):
        _, rows, revision = _snapshot(store, session)
        if uid:
            row = next((r for r in rows if r["id"] == uid), None)
            if not row:
                raise Changed
            return dict(revision=revision, item=_public(row), evidence=governance.evidence(
                store.vault, row.get("source", {})))
        return dict(revision=revision, items=[_public(r) for r in rows],
                    relationship_in_review=store.phase_owned())


def _profile_edit(md: str, retired: list[str], *, old: str, replacement: str,
                  phase_owned: bool) -> str:
    """Preserve unrelated prose, custom sections, comments and frontmatter verbatim."""
    heading = ""
    front = FRONTMATTER_RE.match(md)
    offset = front.end() if front else 0
    out = [md[:offset]]
    added = False
    for line in md[offset:].splitlines(keepends=True):
        if line.startswith("## "):
            heading = partner.canon_section(line[3:].strip()) or line[3:].strip()
        value = line.strip().removeprefix("- ").strip()
        if (value not in retired or
                (heading == partner.PHASE and phase_owned)):
            out.append(line)
        elif value == old and replacement and not added:
            out.append(line.replace(value, replacement, 1))
            added = True
    updated = "".join(out)
    if replacement and not added:
        # A journal correction or a newly lasting request becomes an explicit
        # owner instruction so it reaches even a turn with no vector retrieval.
        marker = re.search(r"^## Don't forget[ \t]*$", updated, re.M)
        if marker:
            return updated[:marker.end()] + "\n- " + replacement + updated[marker.end():]
        return updated.rstrip() + "\n\n## Don't forget\n\n- " + replacement + "\n"
    return updated


def _remove_facts(md: str, retired: list[str]) -> str:
    excluded = {i for i, _, text in gov.facts(md) if text in retired}
    return "".join(line for i, line in enumerate(md.splitlines(keepends=True), 1)
                   if i not in excluded)


def _directive(store, session, body, text, now):
    scope = body["scope"]
    if scope == "until":
        if not now < body["expires"] <= now + 366 * 86400:
            raise ValueError("Choose a future time within a year.")
    elif not session:
        raise ValueError("Connect to chat first or choose an end time.")
    return dict(id=gov.key("request", body["retry"]), text=text, scope=scope,
                session=session if scope != "until" else "",
                expires=body["expires"] if scope == "until" else None)


def _check_text(text: str) -> None:
    if (not text or len(text.splitlines()) != 1 or text.startswith(("#", "- ", "_(", "---"))
            or "\x00" in text):
        raise ValueError("Enter one statement without a heading or list marker.")


def change(store: FileMemoryStore, session: str, body: dict, *, preview: bool,
           logbook=None) -> dict:
    result = _decide(store, session, body, preview=preview, logbook=logbook)
    if text := result.pop("_reindex", ""):
        # A slow provider must never hold the profile lock. Revalidate after
        # embedding in case a second owner edit landed during this one.
        try:
            vector = store.embedder.embed([text])[0]
            with vaultgit.file_lock(store.user_md_path):
                for row in gov.corrected_facts(store.vault):
                    if row["text"] == text and not gov.Policy(store.vault).claim_blocked(text):
                        store.index.upsert(**row, embedding=vector)
        except Exception:
            log.warning("Corrected fact saved to profile. Vector update deferred to rebuild.")
            store.index.mark_behind(dt.date.today().isoformat())
            result["index_pending"] = True
    return result


def _decide(store: FileMemoryStore, session: str, body: dict, *, preview: bool,
            logbook=None) -> dict:
    """Validate and materialise a preview again under lock before applying it."""
    with vaultgit.file_lock(store.user_md_path):
        governance.recover(store.vault)
        data, rows, revision = _snapshot(store, session)
        retry = body["retry"]
        fingerprint = gov.digest(json.dumps([body, session], sort_keys=True))
        for event in data["history"]:
            if event["id"] == retry:
                if event.get("fingerprint") != fingerprint or preview:
                    raise Changed
                return {"saved": True, "revision": revision}
        if revision != body["revision"]:
            raise Changed
        uid, action = body["id"], body["action"]
        selected = next((r for r in rows if r["id"] == uid), None)
        if statement := body.get("statement"):
            # Resolve the reply under the same lock that binds an in-flight
            # turn when it reaches the journal. Either side can arrive first.
            mid = body.get("message", "")
            reply = logbook.reply_to(mid) if mid and logbook else None
            pieces = [statement]
            if reply:
                raw = reply.get("raw") or ""
                text = reply.get("text") or ""
                if raw:
                    pieces.append(raw)
                if text and text != raw:
                    pieces.append(text)
            selected = {"text": statement, "origin": "chat",
                        "source": {"message": mid, "hashes": gov.hashes(*pieces)}}
        if action == "add":
            if uid:
                raise ValueError("Choose a new request.")
            selected = {"text": "", "origin": "new"}
        if not selected or selected["origin"] == "history":
            raise Changed
        if selected.get("section") == partner.PHASE:
            raise ValueError("Review the relationship and correct its underlying evidence.")
        old = selected["text"]
        text = body["text"].strip() if action in ("correct", "add") else old
        if action in ("correct", "add", "lasting"):
            _check_text(text)
        if action == "correct" and text == old:
            raise ValueError("Change the wording before saving.")
        if selected["origin"] == "directive" and action not in ("lasting", "dismiss"):
            raise ValueError("Choose Make lasting or End now.")
        if action in ("lasting", "dismiss") and selected["origin"] != "directive":
            raise ValueError("Choose an active request.")
        now = store.clock.now()
        # Aware: a corrected fact's date becomes its index created_at, and recency
        # subtracts it from an aware now.
        date = dt.datetime.fromtimestamp(now).astimezone().isoformat(timespec="seconds")
        temporary = action in ("temporary", "add")
        directive = _directive(store, session, body, text, now) if temporary else None
        writing = action in ("correct", "lasting")
        if writing and any(t.lower() in text.lower() for t in store.tombstones()):
            raise ValueError("An earlier forget rule covers that wording. Use different wording.")
        source = selected.get("source", {})
        hashes = source.get("hashes", [])
        if writing and any(r["group"] == "active" and r["text"] == text and
                           r["id"] != uid for r in rows):
            raise ValueError("That statement is already in use.")
        retired = [old] if selected["origin"] in ("profile", "fact") else []
        if statement:
            for row in rows:
                if row["origin"] == "profile" and not row["source"].get("owner"):
                    linked = row["source"].get("hashes", [])
                    linked_id = row["source"].get("message")
                    if linked_id and source["message"]:
                        matches = linked_id == source["message"]
                    else:
                        matches = (linked == hashes or
                                   (len(gov.normalized(statement).split()) >= gov.SPECIFIC_WORDS
                                    and linked[:1] == hashes[:1]))
                    if matches:
                        retired.append(row["text"])
                        hashes = linked or hashes
        profile = store.read_user_md()
        facts = gov.read(store.facts_path)
        # Who and phase sometimes echo the name in a Stable bullet.
        names = [m[1] for claim in retired if (m := partner.NAME_RE.search(claim))
                 and claim[:m.start()].strip().lower() in ("", "my", "their", "user's", "the user's")]
        if names:
            for section, value in governance.profile(profile):
                if (section in partner.PROSE_SECTIONS and not
                        (section == partner.PHASE and store.phase_owned())
                        and any(re.search(r"\b" + re.escape(name) + r"\b", value, re.I)
                                for name in names)):
                    retired.append(value)
        # Include spelling variants and exact source echoes in the preview.
        # Apply uses this very list for the working files and the decision.
        excluded = {gov.normalized(t) for t in retired}
        messages = set(hashes)
        for row in rows:
            if (row["group"] == "active" and not row["source"].get("owner")
                    and gov.matches_claim(row["text"], excluded, messages)):
                retired.append(row["text"])
        retired = list(dict.fromkeys(retired))
        result = dict(affected=retired, messages=len(hashes),
                      short_message=bool(statement and
                                         len(gov.normalized(statement).split()) < gov.SPECIFIC_WORDS),
                      replacement=text if writing or temporary else "", action=action,
                      expires=directive and directive["expires"])
        if preview:
            return result

        event = dict(id=retry, fingerprint=fingerprint, action=action, date=date, old=old, target=uid,
                     retired=retired, hashes=hashes, replacement=text if writing else "")
        if source.get("message"):
            event["message"] = source["message"]
        if temporary:
            event["transient"] = gov.digest(gov.normalized(text))
        data["history"].append(event)
        updated = _profile_edit(profile, retired, old=old, replacement=text if writing else "",
                                phase_owned=store.phase_owned())
        remaining = _remove_facts(facts, retired)
        for value in retired:
            data["sources"].pop(gov.key("profile", value), None)
        if writing:
            data["sources"][gov.key("profile", text)] = {
                **source, "claim": uid, "owner": text, "date": date,
                "from_fact": selected["origin"] == "fact" or source.get("from_fact", False),
                "original_date": source.get(
                    "original_date", source.get("date", selected.get("date"))),
                "previous": old, "kind": selected.get("kind") if action == "correct" else "Preference"}
        scoped = [r for r in store.scoped if r["id"] != uid]
        data["timed"] = [r for r in data["timed"] if r["id"] != uid and r["expires"] > now]
        if directive:
            (data["timed"] if directive["scope"] == "until" else scoped).append(directive)
        plan: dict = {"retired": retired}
        if updated != profile:
            plan["soul/USER.md"] = updated
        if remaining != facts:
            plan["memory/semantic/facts.md"] = remaining
        data["pending"] = plan
        gov.save(store.vault, data)
        governance.recover(store.vault)
        store.scoped = scoped
        policy = gov.Policy(store.vault)
        if retired or hashes:
            store.filter_quarantine(policy)
            store.index.remove_blocked(policy.blocked)
        vaultgit.commit(store.vault, "memory: owner reviewed memory", now=True)
        reindex = writing and data["sources"][gov.key("profile", text)]["from_fact"]
        return {"saved": True, "revision": _snapshot(store, session)[2],
                "_reindex": text if reindex else ""}
