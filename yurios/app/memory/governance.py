"""Reconcile profile evidence and gated persona proposals after edits (SPEC §42)."""
from __future__ import annotations

import datetime
from pathlib import Path

from yurios.app import vaultgit
from yurios.app.memory import partner
from yurios.app.memory.policy import Policy, digest, hashes, key, ledger, normalized, read, save
from yurios.characters.soulfiles import FRONTMATTER_RE


def clean_profile(policy: Policy, md: str) -> str:
    """Headings, frontmatter and colons in prose are never speaker labels."""
    if not policy.active:
        return md
    front = FRONTMATTER_RE.match(md)
    offset = front.end() if front else 0
    return md[:offset] + "".join(
        line for line in md[offset:].splitlines(keepends=True)
        if line.startswith("#") or not policy.claim_blocked(line.strip().removeprefix("- ")))


def profile(md: str):
    for label, body in partner.user_sections(md).items():
        heading = partner.canon_section(label) or label
        for line in body.splitlines():
            text = line.strip().removeprefix("- ").strip()
            if text and not text.startswith(("#", "_(")):
                yield heading, text


def bind_exchange(vault: Path, mid: str, user: str, reply: str) -> None:
    """Complete a decision made before this specific chat message had a reply."""
    data = ledger(vault)
    changed = False
    for event in data["history"]:
        if event.get("message") == mid and event.get("hashes") == hashes(user):
            event["hashes"] = hashes(user, reply)
            changed = True
    if changed:
        save(vault, data)


def evidence(vault: Path, source: dict) -> dict:
    """Resolve an exact journal exchange on demand without copying it into state."""
    result = {k: v for k, v in source.items() if k not in ("hashes", "journal")}
    if source.get("journal"):
        day = datetime.date.fromisoformat(source.get("original_date") or source["date"])
        lines = read(vault / f"memory/episodic/{day}.md").splitlines()
        for line in lines:
            if digest(line) == source["journal"]:
                pair = [s.partition(": ")[2] for s in line[9:].strip().split("  ⇄  ", 1)]
                if [digest(normalized(s)) for s in pair] == source["hashes"]:
                    result["messages"] = pair
                break
    return result


def preserve(vault: Path, before: str, after: str) -> str:
    """A nightly classifier cannot drop, rephrase or refile an owner edit."""
    sources = ledger(vault)["sources"]
    pinned = [(h, t) for h, t in profile(before)
              if sources.get(key("profile", t), {}).get("owner") == t]
    if not pinned:
        return after
    front, current = partner.parse_user_md(after)
    _, previous = partner.parse_user_md(before)
    for heading, text in pinned:
        if not heading or heading in partner.PROSE_SECTIONS:
            current[heading] = previous[heading]
        else:
            # Wherever the merge filed it, custom sections included: once,
            # under the heading the owner left it in.
            for section in list(current):
                if not section or section in partner.PROSE_SECTIONS:
                    continue
                current[section] = "\n".join(line for line in current.get(section, "").splitlines()
                                             if line.strip() != "- " + text)
            current[heading] = (current.get(heading, "") + "\n- " + text).strip()
    return partner.render_user_md(front, current)


def extracted(vault: Path, before: str, after: str, source: dict | None = None,
              ops: list[partner.Op] | None = None) -> None:
    """Only attribute lines actually introduced by this merge. One that took the
    place of another keeps the message that taught the other too, as
    `instead_of`: which of the two things they said still holds is known here
    and can only be guessed at later."""
    old = {text for _, text in profile(before)}
    data = ledger(vault)
    active = {key("profile", t) for _, t in profile(after)}
    removed = set(data["sources"]) - active
    ended = {t: taught for t in old if key("profile", t) in removed
             and (taught := data["sources"][key("profile", t)].get("hashes"))}
    for uid in removed:
        del data["sources"][uid]
    changed = bool(removed)
    for heading, text in profile(after):
        if source and text not in old and heading != partner.PHASE:
            op = next((op for op in ops or [] if op.text == text), None)
            earlier = next((h[0] for t, h in ended.items() if op and partner.ends(op, t)), "")
            data["sources"][key("profile", text)] = {
                **source, "basis": op.basis if op else "",
                **({"instead_of": earlier} if earlier else {})}
            changed = True
    if changed:
        save(vault, data)


def withdraw(vault: Path, retired: list[str]) -> None:
    delta = partner.read_persona_delta(vault) or {}
    lines = delta.get("lines", [])
    keep = [line for line in lines if line not in retired]
    if lines != keep:
        partner.write_persona_delta(vault, partner.PersonaDelta(
            lines=keep, phase=delta.get("phase", "early"),
            reason=partner.persona_reason(keep) if keep else "Direction withdrawn"))


def recover(vault: Path) -> None:
    """Finish a decision interrupted between atomic replacements. Fixed targets only."""
    data = ledger(vault)
    if plan := data.pop("pending", None):
        for name in ("soul/USER.md", "memory/semantic/facts.md"):
            if name in plan:
                vaultgit.atomic_write(vault / name, plan[name])
        withdraw(vault, plan["retired"])
        save(vault, data)
