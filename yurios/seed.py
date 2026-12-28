"""Create a Vault from a SOUL folder (SPEC §2.1, §28.1).

Seed ONCE: persona files + soul.yaml → vault/soul/. The two `runtime_only`
files route to their runtime homes, not soul-prose:

  * USER.md    → vault/soul/USER.md            (the partner model)
  * MEMORY.md  → the memory tier:
        "## What I know that matters"            → memory/semantic/facts.md
        "## Things {{user}} asked me to forget"  → memory/semantic/forgotten.md

Both start empty in a fresh Vault — a card handed to someone else begins the
relationship at zero (→ D-014). Then `git init` the Vault: from here on, every
durable change to her mind is a commit (§6.5).

In the package rather than only in `scripts/` so a packaged program's first run
can seed her without a checkout (SPEC §45); `scripts/seed_vault.py` is the
command-line face of `seed`.
"""
from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path

import yaml

from yurios.app import vaultgit
from yurios.app.core.soul import parse_md, split_sections
from yurios.characters.importer import SKILLS_README, WORKSPACE_README
from yurios.mind.dreamjobs import DREAMS_README, seed_job_files
from yurios.mind.workspace import WORKSPACE_GITIGNORE
from yurios.world.inbox import GITIGNORE as INBOX_GITIGNORE

VAULT_GITIGNORE = vaultgit.VAULT_GITIGNORE   # the one canonical list (§4.1)


class SeedError(RuntimeError):
    """The SOUL folder can't seed a Vault."""


class NoGit(SeedError):
    """Git would not start her history. The SOUL and the folder are fine."""


class AlreadySeeded(SeedError):
    """The Vault holds a mind already; seeding again would reset the relationship."""


#: What a seed in progress is called beside its Vault; `sweep` removes any a
#: killed seed left behind.
STAGING_PREFIX = ".seeding-"
#: Written into a staging folder before anything else, and taken out just before
#: it becomes the Vault. `sweep` deletes a folder only when it carries this file
#: with exactly this content: a name alone never proves YuriOS made it.
STAGING_MARKER = ".yurios-seed-staging"
_MARKER_TEXT = "A Vault being seeded by YuriOS. Safe to delete if no seed is running.\n"


def holds_anything(vault: Path) -> bool:
    """Whether `vault` is anything but absent or an empty folder.

    The one question that decides whether seeding may go ahead. A Vault missing
    its `soul/` (a partial restore, a hand-made copy) still holds her memories,
    and seeding over it would replace them with empty templates.
    """
    if vault.is_symlink() or (vault.exists() and not vault.is_dir()):
        return True
    try:
        return vault.is_dir() and any(vault.iterdir())
    except OSError:
        return True                          # unreadable: assume it matters


def sweep(vault: Path) -> None:
    """Remove the staging folders of seeds that were killed before they finished.

    Only safe where no other seed of this Vault can be running: `firstrun.prepare`
    calls it under its lock.
    """
    prefix = f".{vault.name}{STAGING_PREFIX}"
    try:
        # Compared as a plain prefix, never globbed: a Vault named `vault[1]`
        # must not widen what counts as one of its staging folders.
        candidates = [p for p in vault.parent.iterdir() if p.name.startswith(prefix)]
    except OSError:
        return
    for stale in candidates:
        if _is_staging(stale):
            shutil.rmtree(stale, ignore_errors=True)


def _is_staging(folder: Path) -> bool:
    marker = folder / STAGING_MARKER
    try:
        return (folder.is_dir() and not folder.is_symlink()
                and marker.is_file() and not marker.is_symlink()
                and marker.read_text(encoding="utf-8") == _MARKER_TEXT)
    except (OSError, UnicodeDecodeError):
        return False


def seed(soul_src: Path, vault: Path) -> None:
    """Seed a new Vault at `vault`, all or nothing.

    Refuses a `vault` that holds anything. The whole Vault, git history included,
    is built in a staging folder beside it and renamed into place only once it is
    complete. A failure part way leaves no Vault at all, so the next attempt
    starts over instead of mistaking a half-made one for her.
    """
    soul_src, vault = Path(soul_src), Path(vault)
    manifest_path = soul_src / "soul.yaml"
    if not manifest_path.exists():
        raise SeedError(f"no soul.yaml at {soul_src} — is SOUL_SRC right?")
    if (vault / "soul" / "soul.yaml").exists():
        raise AlreadySeeded(f"{vault} is already seeded — the mind lives in the Vault now; "
                            "delete the folder only if you mean to start the relationship over.")
    if holds_anything(vault):
        raise AlreadySeeded(f"{vault} already holds files but no soul/soul.yaml (a partial "
                            "restore?). Seeding would overwrite her memory there; finish "
                            "restoring it, or move it aside to start over.")
    vault.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=f".{vault.name}{STAGING_PREFIX}", dir=vault.parent))
    try:
        (staging / STAGING_MARKER).write_text(_MARKER_TEXT, encoding="utf-8")
        _lay_out(soul_src, manifest_path, staging)
        # ONE git repo — the mind (§4.1). Backed up by copying the folder.
        try:
            vaultgit.ensure_repo(staging)
        except vaultgit.VaultGitError as exc:
            raise NoGit(f"{exc} (is git installed?)") from exc
        # The marker stays until the rename, so a kill during the git steps is
        # still swept, but it is never part of her history.
        exclude = staging / ".git" / "info" / "exclude"
        exclude.parent.mkdir(parents=True, exist_ok=True)
        with exclude.open("a", encoding="utf-8") as handle:
            handle.write(f"\n/{STAGING_MARKER}\n")
        vaultgit.commit(staging, "seed: soul + empty memory (a relationship at zero)")
        if vaultgit.head(staging) is None:
            raise NoGit("git could not record the seed commit (is git installed?)")
        (staging / STAGING_MARKER).unlink()
        if vault.is_dir():
            vault.rmdir()                    # empty, as checked above; fails if it no longer is
        os.rename(staging, vault)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise


def _lay_out(soul_src: Path, manifest_path: Path, vault: Path) -> None:
    """Write the §4.1 skeleton into `vault` (the staging folder)."""
    manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    runtime_only = set(manifest.get("runtime_only", []))

    # persona files + manifest → vault/soul/ (everything except runtime_only)
    soul_dir = vault / "soul"
    soul_dir.mkdir(parents=True, exist_ok=True)
    # Copy only content. The program may be read-only, and its public
    # permissions don't belong on the user's private, editable copies.
    for md in sorted(soul_src.glob("*.md")):
        if md.name in runtime_only or md.name == "README.md":
            continue
        shutil.copyfile(md, soul_dir / md.name)
    shutil.copyfile(manifest_path, soul_dir / "soul.yaml")

    # USER.md → the partner model (starts as the empty-relationship template)
    if "USER.md" in runtime_only:
        shutil.copyfile(soul_src / "USER.md", soul_dir / "USER.md")

    # MEMORY.md → the memory tier (§5.1): it is runtime memory, not persona
    # prose, so it never lands under soul/
    semantic = vault / "memory" / "semantic"
    semantic.mkdir(parents=True, exist_ok=True)
    facts_body, forgotten_body = "", ""
    if "MEMORY.md" in runtime_only:
        _, body = parse_md(soul_src / "MEMORY.md")
        sections = split_sections(body)
        facts_body = sections.get("What I know that matters", "").strip()
        forgotten_body = sections.get(
            "Things {{user}} asked me to forget", "").strip()
    vaultgit.atomic_write(semantic / "facts.md",
                          "# Facts — what she knows that matters\n\n"
                          f"{facts_body}\n")
    vaultgit.atomic_write(semantic / "forgotten.md",
                          "# The forget-ledger — supersede, not delete (§6.7)\n\n"
                          f"{forgotten_body}\n")

    # the rest of the §4.1 skeleton
    (vault / "memory" / "episodic").mkdir(parents=True, exist_ok=True)
    vaultgit.atomic_write(vault / "memory" / "summary.md", "")
    (vault / "state").mkdir(parents=True, exist_ok=True)
    vaultgit.atomic_write(vault / "state" / "sessions.json",
                          '{\n "sessions": {}\n}')
    # The shelf (§20). An empty directory is the whole point: it is where the
    # docs tell you to drop a book, so it has to be there to be dropped into.
    (vault / "knowledge" / "reference").mkdir(parents=True, exist_ok=True)
    # Her desk and her skills (§34) — the same "it has to exist to be dropped
    # into" rule, and each seeded with the note that says what it is for.
    (vault / "workspace").mkdir(parents=True, exist_ok=True)
    (vault / "skills").mkdir(parents=True, exist_ok=True)
    # The desk's ignore file goes down before the seed commit, or this README is
    # tracked forever after (a .gitignore cannot untrack what git already knows).
    vaultgit.atomic_write(vault / "workspace" / ".gitignore", WORKSPACE_GITIGNORE)
    # …and the same rule for her inbox (§18.4): delivery state, which flips on
    # every glance at her room. `Inbox` writes this lazily for vaults that
    # already exist, but seeding it here keeps a fresh one from ever showing an
    # untracked file on its first reach-out.
    vaultgit.atomic_write(vault / "state" / ".gitignore", INBOX_GITIGNORE)
    vaultgit.atomic_write(vault / "workspace" / "README.md", WORKSPACE_README)
    vaultgit.atomic_write(vault / "skills" / "README.md", SKILLS_README)
    # …and the night's roster (§21.2). Seeded with the prompts already compiled
    # into `mind/dreamjobs.py`, so a fresh vault dreams exactly as it did before
    # this folder existed — and the first time somebody edits one, `git log`
    # shows what changed and what it used to say.
    vaultgit.atomic_write(vault / "dreams" / "README.md", DREAMS_README)
    for fname, body in seed_job_files().items():
        vaultgit.atomic_write(vault / "dreams" / fname, body)
    vaultgit.atomic_write(vault / ".gitignore", VAULT_GITIGNORE)
