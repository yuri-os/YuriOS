"""The mind's write path into the Vault (SPEC §15.2, §23.1).

Every durable change the loop makes goes through this object, which enforces
the two rules that make a self-modifying agent shippable rather than terrifying:

  * **The constitution is read-only, even to her.** `soul/CONSTITUTION.md` is
    refused unconditionally — not even a queued proposal may target it. If the
    constraints are editable by the thing they constrain, they are not
    constraints.
  * **Identity surfaces route through the gate.** The other `soul/*.md` files
    are editable, but only with the `gate=True` token the self-edit flow
    (mind/selfedit.py) holds — a store or a stray ACT can't quietly become who
    she is.

Writes reuse the Build #1 atomic-write discipline, and the loop calls
`commit_if_dirty()` once per tick: exactly one commit per tick that changed
anything; an uneventful tick commits nothing, and that is not an error.

"Changed anything" is meant literally. A write whose content matches what is
already on disk is not a change — it is a glance — and it neither touches the
file nor sets the dirty flag. Without that, any caller that re-saves unchanged
state each tick (a world snapshot, a progress ledger) turns the loop into a
commit-per-heartbeat machine: git sees no diff in the file that was rewritten,
but the commit still fires and sweeps up whatever else happens to be in the
working tree. Callers should therefore route state files through `write_json()`
rather than saving them behind the vault's back and calling `mark_dirty()`.
"""
from __future__ import annotations

import json
import logging
import threading
from pathlib import Path
from typing import Any

from yurios.app import vaultgit

log = logging.getLogger("mind.vault")


class ConstitutionReadOnly(PermissionError):
    def __init__(self, rel: str):
        super().__init__(f"the constitution is read-only, even to her: {rel}")


class NotProposable(PermissionError):
    """A proposal against a `soul/` file no proposal may change (§23.2)."""

    def __init__(self, rel: str):
        super().__init__(
            f"{rel} is not a soul file a proposal may change — one of "
            + ", ".join(sorted(MindVault.PROPOSABLE_SOUL)))


class MindVault:
    """All the mind's Vault mutations; identity writes carry a gate token."""

    EDITABLE_SOUL = {"PERSONA.md", "SCENARIO.md", "EXAMPLES.md", "WORLD.md",
                     "NOTES.md", "USER.md", "MEMORY.md", "BOOTSTRAP.md"}
    #: The soul files a proposal may change (§23.2, §41.5) — whoever proposes
    #: it: her `propose_edit`, a block's `soul_proposals`, housekeeping. The
    #: editable ones minus the three the runtime writes for her (USER.md is the
    #: partner model's, MEMORY.md and BOOTSTRAP.md are seeded and kept), and
    #: never `soul.yaml`, which no shape check covers and whose break stops
    #: her loading at all.
    PROPOSABLE_SOUL = frozenset(EDITABLE_SOUL - {"USER.md", "MEMORY.md", "BOOTSTRAP.md"})

    def __init__(self, vault: Path):
        self.vault = Path(vault)
        self._dirty = False
        self._commit_lock = threading.Lock()

    def _check(self, rel: str, *, gate: bool) -> Path:
        if not isinstance(rel, str) or "\x00" in rel or not rel.strip():
            raise PermissionError(f"invalid vault path: {rel!r}")
        base = self.vault.resolve()
        p = (self.vault / rel).resolve()
        # Containment by path parts, not string prefix: "/data/vault-backup"
        # starts with "/data/vault" but is not inside it.
        if not p.is_relative_to(base):
            raise PermissionError(f"path escapes the vault: {rel}")
        parts = p.relative_to(base).parts
        if not parts:
            raise PermissionError(f"cannot write the vault root: {rel}")
        if any(part.startswith(".") for part in parts):
            raise PermissionError(f"dotfile/dotdir paths are off-limits: {rel}")
        if parts[0].casefold() == "soul":
            name = parts[-1] if len(parts) > 1 else ""
            if name.casefold() == "constitution.md":
                raise ConstitutionReadOnly(rel)
            if name.casefold() == "soul.yaml":
                raise PermissionError(
                    "soul/soul.yaml is not writable through MindVault")
            if not gate:
                raise PermissionError(
                    f"identity surface {name or rel} requires the gated self-edit flow")
        return p

    def write(self, rel: str, content: str, *, gate: bool = False) -> Path:
        p = self._check(rel, gate=gate)
        if (file := vaultgit.StateFile(p)).unwritten() is not None:
            file.write_text(content)       # behind the save it follows, not under it
            self._dirty = True
            return p
        if p.exists() and p.read_text(encoding="utf-8") == content:
            return p                       # a glance, not a change
        vaultgit.atomic_write(p, content)
        self._dirty = True
        return p

    def save(self, rel: str, content: str) -> None:
        """`write` for a file changed from the event loop: the state writer does
        the write, `read` sees it at once, and the tick waits for it to land
        before it lets go of the signals behind it (SPEC §15.4)."""
        file = vaultgit.StateFile(self._check(rel, gate=False))
        if file.read_text() != content:
            file.write_text(content)
            self._dirty = True

    def write_json(self, rel: str, obj: Any, *, gate: bool = False) -> Path:
        """A state file, in the one JSON shape the Vault uses everywhere
        (mind/util.write_json). Change-detecting, like every other write."""
        return self.write(
            rel, json.dumps(obj, ensure_ascii=False, indent=2) + "\n", gate=gate)

    def append(self, rel: str, content: str, *, gate: bool = False) -> Path:
        p = self._check(rel, gate=gate)
        if not content:
            return p                       # appending nothing is not a change
        vaultgit.atomic_append(p, content)
        self._dirty = True
        return p

    def read(self, rel: str, default: str = "") -> str:
        if not isinstance(rel, str) or "\x00" in rel or not rel.strip():
            raise PermissionError(f"invalid vault path: {rel!r}")
        base = self.vault.resolve()
        p = (self.vault / rel).resolve()
        if not p.is_relative_to(base):
            raise PermissionError(f"path escapes the vault: {rel}")
        parts = p.relative_to(base).parts
        if not parts or any(part.startswith(".") for part in parts):
            raise PermissionError(f"dotfile/dotdir paths are off-limits: {rel}")
        text = vaultgit.StateFile(p).read_text()
        return default if text is None else text

    def mark_dirty(self) -> None:
        self._dirty = True

    def commit_if_dirty(self, message: str, *, now: bool = False) -> None:
        """One commit per dirty tick (SPEC §15.1). Uses the Build #1
        git spine; a Vault that isn't a repo (bare tests) is tolerated.

        `now=True` for a change *you* made through a route rather than one a
        tick made: those must not wait out the Vault's daily window, because
        waiting means being swept into the next tick's commit and labelled with
        it (§2.1).

        The flag is cleared *before* the commit so a write landing during it
        dirties the next one, and put back if the commit fails, so the next
        call tries again rather than waiting for some unrelated write. A bare
        directory fails every time and says so quietly; a real repo failing —
        a stale index.lock, ownership, a full disk — is a history that has
        stopped being written, and says so out loud."""
        with self._commit_lock:
            if not self._dirty:
                return
            self._dirty = False
            try:
                vaultgit.commit(self.vault, message, now=now)
            except Exception:  # noqa: BLE001 — never let bookkeeping kill the loop
                self._dirty = True
                if (self.vault / ".git").exists():
                    log.warning("vault commit failed (%s)", message, exc_info=True)
                else:
                    log.debug("vault commit skipped (not a repo)", exc_info=True)
