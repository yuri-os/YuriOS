"""The desk (SPEC §34) — a corner of the Vault she may write in without asking.

Every other write path in the mind is narrow on purpose. `memory/` is grown by
DREAM, `world/` by SENSE, `goals.md` by the goal store, `soul/` only through the
gated self-edit flow. That is the right shape for the things she *is*, and the
wrong shape for the things she is *doing*: a half-finished comparison of three
paddle-board brands, the notes behind a research question, a draft of something
she hasn't decided to say yet. Those need a surface with no schema and no
ceremony, or they don't get written down at all.

`vault/workspace/` is that surface, and `vault/skills/` is the same primitive
pointed at instructions instead of notes. Both live inside the Vault, so both
move when you copy her folder — but only one of them is versioned, and the split
is the point:

  * **The desk is not git-tracked.** Scratch churns. A note rewritten four times
    while she works through something is four commits of a file nobody will ever
    read a diff of, and the Vault's `git log` is supposed to be the diary of how
    she grew — putting working drafts in it buries the entries that matter under
    the ones that don't. `workspace/.gitignore` says so from inside the folder.
  * **Skills are.** A skill is a durable statement about how she does something.
    Changing one is exactly the kind of change worth being able to read, revert
    and carry, and they are written rarely enough that the history stays legible.

The sandbox is the whole design, and it is deliberately dull:

  * **Relative, inside, and no dotfiles.** `resolve()` refuses an absolute path,
    a `..` that climbs out, and any component beginning with `.` — the last one
    because `.git/`, `.gitignore` and `.env` all live within reach of a root
    that is otherwise hers, and none of them are notes.
  * **`soul/` is not a desk folder.** Her read hand opens her real soul files
    by that path (SPEC §23.3); a desk folder of the same name would make one
    path mean two files.
  * **Symlinks are resolved before the check, not after.** A link planted inside
    the desk that points at `soul/CONSTITUTION.md` is caught by the same test as
    a `../` would be.
  * **Bounded.** One file, the whole tree, and the file count are capped. She is
    not adversarial, but a loop that appends every tick is not adversarial
    either and fills a disk just as well.

Nothing here executes, imports, or interprets what it stores — the desk holds
inert text, and the future code harness gets its own workspace outside the
Vault precisely so that "she can write here" and "this can run" never become the
same sentence (SPEC §28's workshop).

This module holds no `MindVault` and no `Clock`. It is imported by the tick loop
*and* by the tool server, which is a different process with no runtime at all,
so it must work knowing nothing but a path.
"""
from __future__ import annotations

import json
import logging
import re
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

import yaml

from yurios.app.vaultgit import atomic_write, file_lock

from .util import closing

#: The desk folder a document you hand her lands in (SPEC §34.6).
INBOX = "inbox"


def handed_over(rel: str) -> bool:
    """Whether a desk path is a document somebody handed her, not a note of hers.

    Split as `Workspace.resolve` splits it, and by case-folded name: on a disk
    that ignores case, `Inbox/x.md` opens the same file."""
    parts = [p for p in str(rel or "").strip().replace("\\", "/").split("/")
             if p not in ("", ".")]
    return bool(parts) and parts[0].casefold() == INBOX

log = logging.getLogger("mind.workspace")

FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n", re.DOTALL)
HEADING_RE = re.compile(r"\s{0,3}(?P<marks>#{1,6})\s+(?P<title>.*?)\s*#*\s*")
HEADING_NUMBER_RE = re.compile(r"^(?:\d+(?:\.\d+)*[.)]?|[A-Za-z][.)])\s+")

#: Written *inside* `workspace/`, for the reason `KnowledgeStore.INDEX_GITIGNORE`
#: gives at length: a Vault's own `.gitignore` is written once at seed time and
#: never refreshed, so a line added there today protects nobody's existing vault.
#: A `.gitignore` inside the directory it describes needs no migration to arrive.
#:
#: `*` covers this file too, which is deliberate and is what the knowledge index
#: already does — git keeps honouring a `.gitignore` it is not tracking.
WORKSPACE_GITIGNORE = (
    "# Her desk is scratch, and scratch churns (§34.1). A draft rewritten four\n"
    "# times while she works something out is four commits of a diff nobody will\n"
    "# read, and the Vault's git log is meant to be the diary of how she grew.\n"
    "# The files are still here, still hers, and still travel when you copy the\n"
    "# folder — they are just not history. Skills next door ARE versioned.\n"
    "*\n")

#: Per-file and whole-tree ceilings. Generous for prose, small enough that a
#: runaway append is a caught error rather than a full disk.
MAX_FILE_BYTES = 256_000
MAX_TREE_BYTES = 32_000_000
MAX_FILES = 2_000

#: The tool names `world/tools/server.py` advertises for these two stores.
#:
#: They live here rather than there because three modules in two *processes*
#: have to agree on them and none of them can import the server: the host builds
#: the guard's rate buckets from these (world/main.py), and `_realise` decides
#: from them whether a call just changed the Vault (world/brain.py). A name that
#: drifts out of one of those lists fails silently — an unrationed hand, or a
#: write that never gets committed — so there is one list.
DESK_TOOLS = ("list_notes", "read_note", "count_note_lines", "write_note",
              "append_note", "edit_note", "delete_note")
SKILL_TOOLS = ("read_skill", "write_skill", "delete_skill")
#: The subset that changes files, and so dirties the Vault.
DESK_WRITE_TOOLS = ("write_note", "append_note", "edit_note", "delete_note",
                     "write_skill", "delete_skill")


class OutsideTheDesk(PermissionError):
    """A path that would land outside the workspace root."""

    def __init__(self, rel: str, reason: str):
        self.rel, self.reason = rel, reason
        super().__init__(f"{rel!r} is not a place on the desk: {reason}")


class SoulIsNotTheDesk(OutsideTheDesk):
    """`soul/…` named on the desk. The read hand opens her real soul files by
    that path (SPEC §23.3), so a desk folder of the same name would be one
    path meaning two files: a note written there "succeeds", and reading it
    back hands her the soul file instead, as if the write were lost."""

    def __init__(self, rel: str):
        super().__init__(rel, "soul/ is your soul, not a place on your desk — "
                              "read a soul file with read_note(\"soul/PERSONA.md\") "
                              "and change one with propose_edit, where you have them")


#: Top-level names the desk never hands out, because a path under them means
#: something else to her hands (SPEC §34.2).
RESERVED = ("soul",)


class DeskFull(OSError):
    """A write that would breach one of the ceilings above."""


@dataclass
class Entry:
    """One file on the desk, as the tools and the debug page report it."""
    path: str            # relative to the root, forward slashes, always
    bytes: int
    mtime: float
    is_dir: bool = False

    def as_dict(self) -> dict:
        return {"path": self.path, "bytes": self.bytes,
                "mtime": self.mtime, "dir": self.is_dir}


#: A desk file named for a day — the diary's and the stock-take's shape.
DATED_RE = re.compile(r"(?:^|/)\d{4}-\d{2}-\d{2}\.md$")

#: The §34.5 block's bounds. Whole sentences up to these, so the block costs a
#: few hundred tokens a turn however long the night's writing ran.
ON_MIND_DIARY_CHARS = 500
ON_MIND_STRATEGY_CHARS = 500
ON_MIND_GOAL_CHARS = 240
ON_MIND_GOALS = 4

#: A goal desk entry that only records a hand's result. The step's own words
#: sit beside it (goalwork.journal_reach); the result line is not thinking.
#: Entries written before one-entry-a-step still read this way.
_TOOL_LOG = ("reached for ", "wanted to ", "goal complete")

#: The line a step's desk entry lists its calls under (SPEC §22.3), below her
#: own words. Readers that want the words stop at it (`desk_words`).
DESK_DONE = "done in this step:"


def desk_words(entry: str) -> str:
    """A desk entry's words, without the list of calls under them."""
    head, found, _ = (entry or "").partition(f"\n{DESK_DONE}\n")
    if not found and (entry or "").startswith(f"{DESK_DONE}\n"):
        return ""
    return head


def _body(text: str) -> str:
    """A desk note without its `# heading` lines."""
    return "\n".join(line for line in (text or "").splitlines()
                     if not line.lstrip().startswith("#")).strip()


def last_entry(desk: str, limit: int) -> str:
    """The last words she left on a goal's desk file, minus the tool log."""
    for body in reversed(re.split(r"^## .*$", desk or "", flags=re.MULTILINE)):
        kept = []
        for line in desk_words(body.strip()).splitlines():
            line = line.strip()
            if line.lower().startswith("think "):
                line = line[6:].strip()
            if line and not line.lower().startswith(_TOOL_LOG):
                kept.append(line)
        if kept:
            return closing(" ".join(kept), limit)
    return ""


class Workspace:
    """A sandboxed directory tree, addressed by relative path.

    The root is created on construction — best-effort, like the knowledge
    shelf's: a Vault on a read-only mount is a strange configuration, not a
    reason to refuse to build the mind.
    """

    #: Dropped into the root on construction when set. The desk sets it (scratch
    #: is not history); `SkillStore` clears it, because a skill *is*.
    GITIGNORE: str | None = WORKSPACE_GITIGNORE

    def __init__(self, root: Path, *, max_file_bytes: int = MAX_FILE_BYTES,
                 max_tree_bytes: int = MAX_TREE_BYTES, max_files: int = MAX_FILES):
        self.root = Path(root)
        self.max_file_bytes = max_file_bytes
        self.max_tree_bytes = max_tree_bytes
        self.max_files = max_files
        self._ensure()

    def _ensure(self) -> None:
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            ignore = self.root / ".gitignore"
            if self.GITIGNORE and not ignore.exists():
                ignore.write_text(self.GITIGNORE, encoding="utf-8")
        except OSError:
            log.warning("couldn't create the workspace at %s", self.root,
                        exc_info=True)

    # ------------------------------------------------------------------ paths

    def resolve(self, rel: str) -> Path:
        """The absolute path for a desk-relative one, or raise.

        Every read and write in this class goes through here, including the
        ones that only *list*, so there is exactly one place the sandbox is
        enforced and no caller can accidentally skip it.
        """
        raw = str(rel or "").strip().replace("\\", "/")
        if not raw:
            raise OutsideTheDesk(rel, "no path given")
        if raw.startswith("/") or (len(raw) > 1 and raw[1] == ":"):
            raise OutsideTheDesk(rel, "must be relative to the workspace")
        parts = [p for p in raw.split("/") if p not in ("", ".")]
        if not parts:
            raise OutsideTheDesk(rel, "no path given")
        if parts[0].casefold() in RESERVED:
            raise SoulIsNotTheDesk(rel)
        for part in parts:
            if part == "..":
                raise OutsideTheDesk(rel, "no climbing out with '..'")
            if part.startswith("."):
                raise OutsideTheDesk(rel, f"no dotfiles or dotdirs ({part})")
        # resolve() follows symlinks, so a link planted inside the desk that
        # points out of it fails the containment test below rather than
        # sneaking past a purely textual check
        root = self.root.resolve()
        target = (root / "/".join(parts)).resolve()
        if target != root and root not in target.parents:
            raise OutsideTheDesk(rel, "resolves outside the workspace")
        return target

    def relative(self, path: Path) -> str:
        return Path(path).resolve().relative_to(self.root.resolve()).as_posix()

    # ------------------------------------------------------------------- read

    def exists(self, rel: str) -> bool:
        try:
            return self.resolve(rel).is_file()
        except OutsideTheDesk:
            return False

    def read(self, rel: str, default: str | None = None) -> str:
        path = self.resolve(rel)
        if not path.is_file():
            if default is not None:
                return default
            raise FileNotFoundError(f"nothing on the desk at {rel}")
        return path.read_text(encoding="utf-8", errors="replace")

    def read_lines(self, rel: str, *, start_line: int = 1,
                   end_line: int = 0) -> tuple[str, int, int, int]:
        """A 1-based, inclusive range plus its actual bounds and line count."""
        lines = self.read(rel).splitlines(keepends=True)
        count = len(lines)
        if start_line < 1:
            raise ValueError("start_line must be 1 or greater")
        if count and start_line > count:
            raise ValueError(f"start_line {start_line} is beyond the last line ({count})")
        if not count:
            return "", 0, 0, 0
        if end_line == 0:
            end_line = count
        if end_line < start_line:
            raise ValueError("end_line must be 0 or no smaller than start_line")
        end_line = min(end_line, count)
        return "".join(lines[start_line - 1:end_line]), start_line, end_line, count

    def line_count(self, rel: str) -> int:
        """The number of logical lines in one note."""
        return len(self.read(rel).splitlines())

    def list(self, sub: str = "", *, recursive: bool = True) -> list[Entry]:
        """Everything under `sub` (the whole desk by default), sorted by path.

        Dotfiles, and anything under a top-level `soul/` left from before it
        was reserved, are skipped rather than refused: `resolve()` won't hand
        one out, so listing one would advertise a path no other method opens.
        """
        base = self.resolve(sub) if sub else self.root
        if not base.is_dir():
            return []
        walk = base.rglob("*") if recursive else base.iterdir()
        out: list[Entry] = []
        for path in walk:
            try:
                rel = self.relative(path)
            except ValueError:
                continue                    # a symlink out; not ours to report
            parts = Path(rel).parts
            if any(part.startswith(".") for part in parts) or (
                    parts and parts[0].casefold() in RESERVED):
                continue                    # as with dotfiles: resolve() won't open it
            try:
                st = path.stat()
            except OSError:
                continue
            out.append(Entry(path=rel, bytes=0 if path.is_dir() else st.st_size,
                             mtime=st.st_mtime, is_dir=path.is_dir()))
        out.sort(key=lambda e: e.path)
        return out

    def usage(self) -> tuple[int, int]:
        """(files, bytes) on the desk right now — what the ceilings measure."""
        files = [e for e in self.list() if not e.is_dir]
        return len(files), sum(e.bytes for e in files)

    # ------------------------------------------------------------------ write

    def _check_room(self, path: Path, incoming: int) -> None:
        if incoming > self.max_file_bytes:
            raise DeskFull(f"that file is {incoming} bytes; the limit is "
                           f"{self.max_file_bytes}")
        files, total = self.usage()
        existing = path.stat().st_size if path.is_file() else 0
        if not path.is_file() and files + 1 > self.max_files:
            raise DeskFull(f"the workspace already holds {files} files "
                           f"(limit {self.max_files}) — clear something first")
        if total - existing + incoming > self.max_tree_bytes:
            raise DeskFull(f"the workspace is full ({total} bytes, limit "
                           f"{self.max_tree_bytes}) — clear something first")

    def write(self, rel: str, text: str) -> Entry:
        path = self.resolve(rel)
        data = text if text.endswith("\n") or not text else text + "\n"
        with file_lock(path):
            self._check_room(path, len(data.encode("utf-8")))
            path.parent.mkdir(parents=True, exist_ok=True)
            atomic_write(path, data)
            st = path.stat()
        return Entry(path=self.relative(path), bytes=st.st_size, mtime=st.st_mtime)

    def append(self, rel: str, text: str) -> Entry:
        path = self.resolve(rel)
        with file_lock(path):
            prior = path.read_text(encoding="utf-8") if path.is_file() else ""
            if prior and not prior.endswith("\n"):
                prior += "\n"
            return self.write(rel, prior + text)

    def edit(self, rel: str, old_text: str, new_text: str) -> Entry:
        """Replace one exact passage in an existing note.

        Requiring exactly one match makes a stale read or underspecified edit a
        refusal instead of a quiet change to the wrong repeated passage. A
        single Markdown heading also matches its title without caring about its
        nesting level or number, so a model can address a section reliably.
        """
        with file_lock(self.resolve(rel)):
            return self._edit_locked(rel, old_text, new_text)

    def _edit_locked(self, rel: str, old_text: str, new_text: str) -> Entry:
        if not old_text:
            raise ValueError("old_text must be a non-empty exact passage from the note")
        if old_text == new_text:
            raise ValueError("old_text and new_text are identical; set new_text to "
                             "an empty string to delete a duplicate passage")
        prior = self.read(rel)
        matched_text = old_text
        matches = prior.count(matched_text)
        if matches == 0 and "\n" in old_text and r"\n" in old_text:
            # Models occasionally double-escape a newline, sometimes leaving a
            # stray backslash before the real line break. Only recover this
            # mixed representation, not all text.
            matched_text = (old_text.replace("\\\r\n", "\n").replace("\\\n", "\n")
                              .replace(r"\r\n", "\n").replace(r"\n", "\n"))
            matches = prior.count(matched_text)
        if matches == 0:
            requested = self._heading_title(matched_text)
            heading_matches = [] if requested is None else [
                match for match in re.finditer(r"^.*$", prior, re.MULTILINE)
                if self._heading_title(match.group()) == requested]
            if len(heading_matches) == 1:
                match = heading_matches[0]
                return self.write(rel, prior[:match.start()] + new_text + prior[match.end():])
            if len(heading_matches) > 1:
                raise ValueError("that heading appears more than once; include its exact text")
            raise ValueError("old_text does not appear in that note; read it again first")
        if matches > 1:
            if not new_text:
                # A duplicate-deletion request should keep the original and
                # remove the later copy, rather than asking the model to
                # reconstruct a fragile line range solely to select it.
                index = prior.rfind(matched_text)
                data = prior[:index] + prior[index + len(matched_text):]
                if index + len(matched_text) == len(prior):
                    data = data.rstrip()
                return self.write(rel, data)
            raise ValueError("old_text appears more than once; include more surrounding text")
        return self.write(rel, prior.replace(matched_text, new_text, 1))

    def edit_lines(self, rel: str, *, start_line: int, end_line: int,
                   new_text: str) -> Entry:
        """Replace one 1-based, inclusive line range; empty text deletes it."""
        prior = self.read(rel)
        lines = prior.splitlines(keepends=True)
        count = len(lines)
        if start_line < 1 or end_line < start_line or end_line > count:
            raise ValueError(
                f"line range must be within 1-{count}, with end_line no smaller "
                "than start_line")
        replacement = new_text
        if replacement and not replacement.endswith("\n"):
            replacement += "\n"
        data = "".join(lines[:start_line - 1]) + replacement + "".join(lines[end_line:])
        if not replacement and end_line == count:
            data = data.rstrip()
        return self.write(rel, data)

    @staticmethod
    def _heading_title(text: str) -> str | None:
        """Normalize one ATX heading's title for the narrow heading fallback."""
        heading = Workspace._heading(text)
        return heading[1] if heading is not None else None

    @staticmethod
    def _heading(text: str) -> tuple[int, str] | None:
        match = HEADING_RE.fullmatch(text)
        if match is None:
            return None
        title = HEADING_NUMBER_RE.sub("", match.group("title")).strip().casefold()
        return len(match.group("marks")), title

    def delete(self, rel: str) -> bool:
        """Remove one file. Directories are left alone — an empty folder costs
        nothing and "delete" that can recurse is a different, scarier verb."""
        path = self.resolve(rel)
        if not path.is_file():
            return False
        path.unlink()
        return True

    # --------------------------------------------------------------- for DREAM

    def digest(self, *, limit: int = 40,
               labels: Mapping[str, str] | None = None) -> str:
        """A compact index of the desk for a prompt: path, size, last touched.

        Dream jobs and the prompt's workspace slot both want "what is on the
        desk" without any of the contents; this is that, cheap enough to build
        every time it's asked for. `labels` says what a path is when its name
        cannot — a goal's desk file is `goals/<id>.md`, and five of those
        unlabelled were five files nobody could tell apart (`GoalStore.desk_labels`).
        """
        entries = [e for e in self.list() if not e.is_dir]
        if not entries:
            return ""
        entries.sort(key=lambda e: e.mtime, reverse=True)
        labels = labels or {}
        lines = [f"- {e.path} ({e.bytes}b)"
                 + (f" — {labels[e.path]}" if e.path in labels else "")
                 for e in entries[:limit]]
        if len(entries) > limit:
            lines.append(f"- …and {len(entries) - limit} more")
        return "\n".join(lines)

    def latest_dated(self, folder: str) -> tuple[str, str]:
        """`(day, text)` of the newest `<folder>/YYYY-MM-DD.md`, or `("", "")`.

        By name, not mtime: the night writes yesterday's entry today, and a
        folder's README sorts after every date.
        """
        try:
            entries = self.list(folder, recursive=False)
        except (OutsideTheDesk, OSError):
            return "", ""
        days = sorted(e.path for e in entries
                      if not e.is_dir and DATED_RE.search(e.path))
        if not days:
            return "", ""
        try:
            text = self.read(days[-1], default="") or ""
        except (OutsideTheDesk, OSError):
            return "", ""
        return Path(days[-1]).stem, text

    def on_your_mind(self, goals, *, user_name: str = "them",
                     goal_desk: str = "goals/{id}.md",
                     block_notes=()) -> str:
        """The chat prompt's window onto her own recent thinking (SPEC §34.5).

        The digest above is paths; the goal list is titles. Neither carries
        what she *thought* — the close of last night's diary, where the
        stock-take landed, the last line she left on each goal she is working
        — so the self that talks to you never met the self that writes. This
        is that, bounded, and labelled as what it is: her writing, which is
        not a record of events. The desk has held a diary entry describing a
        conversation that never happened; shown unlabelled, she would have
        spoken as though it had.
        """
        lines: list[str] = []
        day, text = self.latest_dated("diary")
        words = closing(_body(text), ON_MIND_DIARY_CHARS)
        if words:
            lines.append(f"From your diary ({day}): {words}")
        day, text = self.latest_dated("strategy")
        words = closing(_body(text), ON_MIND_STRATEGY_CHARS)
        if words:
            lines.append(f"From your last stock-take ({day}): {words}")
        working = []
        for goal in list(goals)[-ON_MIND_GOALS:]:
            try:
                desk = self.read(goal_desk.format(id=goal.id), default="") or ""
            except (OutsideTheDesk, OSError):
                continue
            left = last_entry(desk, ON_MIND_GOAL_CHARS)
            if left:
                working.append(f"- {goal.text}: {left}")
        if working:
            lines.append("Where you left your goals:\n" + "\n".join(working))
        # The close of a block's scratchpad (§41.4, §34.5): her own reading of
        # where things stand, and so labelled like everything else here.
        lines.extend(str(n) for n in block_notes if str(n).strip())
        if not lines:
            return ""
        return ("## ON YOUR MIND\n\n"
                "Your own private writing from between conversations: the end "
                "of your last diary entry, your last stock-take, your notes on "
                "what you keep track of, and where you left the goals you are "
                "working on. It is what you were "
                "thinking, not a record of what happened — if it says you told "
                f"{user_name} something or did something with them, only this "
                "conversation and the memory blocks can say whether that "
                "happened. Let it shape what you care about and what you bring "
                "up; never present it as something that took place.\n\n"
                + "\n".join(lines))

    def gather(self, paths: list[str], *, max_chars: int = 6000) -> str:
        """Several desk files concatenated under their names, capped whole.

        The cap is on the *result*, not per file, because the caller is filling
        one prompt slot and cares about that total; files are taken in the order
        given, and the first one that doesn't fit ends the gather.
        """
        out: list[str] = []
        spent = 0
        for rel in paths:
            try:
                text = self.read(rel)
            except (OutsideTheDesk, FileNotFoundError, OSError):
                continue
            block = f"--- {rel} ---\n{text.strip()}\n"
            if spent + len(block) > max_chars:
                break
            out.append(block)
            spent += len(block)
        return "\n".join(out)

    def tokens(self) -> int:
        """Rough size of the whole desk, for the budget's benefit — the same
        chars/4 estimate `estimate_tokens` makes, without building the string
        it would need to measure."""
        return max(0, self.usage()[1] // 4)


# --------------------------------------------------------------------- skills


@dataclass
class Skill:
    """One thing she knows how to do, as a folder with a `SKILL.md` in it."""
    name: str
    description: str
    body: str
    path: str                       # "<name>/SKILL.md", relative to skills/
    author: str = ""                # "you" | "her" | whatever the file says
    enabled: bool = True
    files: list[str] = None         # supporting files beside the SKILL.md

    def __post_init__(self):
        self.files = self.files or []

    def as_dict(self, *, body: bool = False) -> dict:
        out = {"name": self.name, "description": self.description,
               "path": self.path, "author": self.author,
               "enabled": self.enabled, "files": self.files}
        if body:
            out["body"] = self.body
        return out


SKILL_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,48}$")

def _yaml_str(value: str) -> str:
    """One frontmatter value as a double-quoted scalar. JSON's string syntax is
    YAML's, so this round-trips anything — colons, `#`, quotes, unicode."""
    return json.dumps(value, ensure_ascii=False)


SKILL_TEMPLATE = """---
name: {name}
description: {description}
author: {author}
enabled: true
---

{body}
"""


class SkillStore(Workspace):
    """`vault/skills/` — instructions she can be handed, or write herself.

    A skill is a folder with a `SKILL.md`: YAML frontmatter naming it and, more
    importantly, *describing when to reach for it*, then a body of instructions.
    The two halves are loaded at different times and that is the whole point of
    the format — every turn carries the catalog (name + description, a line
    each, cheap enough to always send), and the body is pulled only once she has
    decided this is the skill the moment calls for. A store of twenty skills
    costs twenty lines of context until one of them is actually used.

    Supporting files sit beside the `SKILL.md` in the same folder and are hers
    to read through the desk tools; nothing here loads them implicitly.

    Unlike the desk, skills are **versioned**: a skill is a durable statement
    about how she does something, changing one is exactly the kind of change
    worth being able to read back and revert, and they are written rarely enough
    that the history stays legible.
    """

    GITIGNORE = None

    # ------------------------------------------------------------------- read

    def names(self) -> list[str]:
        if not self.root.is_dir():
            return []
        return sorted(
            p.name for p in self.root.iterdir()
            if p.is_dir() and not p.name.startswith(".")
            and (p / "SKILL.md").is_file())

    def get(self, name: str) -> Skill | None:
        rel = f"{name}/SKILL.md"
        try:
            text = self.read(rel)
            folder = self.resolve(name)
            files = sorted(p.name for p in folder.iterdir()
                           if p.is_file() and p.name != "SKILL.md"
                           and not p.name.startswith("."))
        except (OutsideTheDesk, FileNotFoundError, OSError):
            return None
        front, body = self._split(text)
        return Skill(
            name=str(front.get("name") or name),
            description=str(front.get("description") or "").strip(),
            body=body.strip(), path=rel,
            author=str(front.get("author") or ""),
            enabled=front.get("enabled", True) is not False,
            files=files)

    def all(self) -> list[Skill]:
        found = (self.get(n) for n in self.names())
        return [s for s in found if s is not None]

    @staticmethod
    def _split(text: str, *, strict: bool = False) -> tuple[dict, str]:
        m = FRONTMATTER_RE.match(text)
        if not m:
            if strict:
                raise ValueError("SKILL.md needs YAML frontmatter between --- lines")
            return {}, text
        try:
            front = yaml.safe_load(m.group(1)) or {}
        except yaml.YAMLError as exc:
            if strict:
                raise ValueError(f"Invalid YAML frontmatter: {exc}") from exc
            log.warning("a SKILL.md has unreadable frontmatter; treating it as "
                        "bodyless prose")
            return {}, text
        if strict and not isinstance(front, dict):
            raise ValueError("SKILL.md frontmatter must contain named fields")
        return (front if isinstance(front, dict) else {}), text[m.end():]

    # ---------------------------------------------------------------- catalog

    def catalog(self, *, limit: int = 40) -> str:
        """The always-on half: one line per enabled skill, for the prompt.

        Returns "" when there are none, so the assembler can drop the whole
        block rather than send a heading with nothing under it.
        """
        lines = [f"- {s.name} — {s.description}" for s in self.all()
                 if s.enabled and s.description][:limit]
        return "\n".join(lines)

    # ------------------------------------------------------------------ write

    @staticmethod
    def _is_safe_folder_name(name: str) -> bool:
        return (
            isinstance(name, str)
            and bool(name.strip())
            and "\x00" not in name
            and "/" not in name
            and "\\" not in name
            and name not in (".", "..")
            and not name.startswith(".")
        )

    def write_file(self, name: str, text: str) -> None:
        """Save the human editor's whole file, including custom metadata."""
        if not self._is_safe_folder_name(name):
            raise ValueError(f"invalid skill folder name: {name!r}")
        if not SKILL_NAME_RE.match(name) and not (self.root / name).is_dir():
            raise ValueError(
                "a skill name is lowercase letters, digits and hyphens "
                f"(1-49 chars); {name!r} isn't one")
        if len(text.encode("utf-8")) > self.max_file_bytes:
            raise DeskFull(f"SKILL.md exceeds the {self.max_file_bytes}-byte limit")
        front, _ = self._split(text, strict=True)
        description = front.get("description")
        if not isinstance(description, str) or not description.strip():
            raise ValueError("A skill needs a description of when to use it")
        if "name" in front and front["name"] != name:
            raise ValueError(f"The skill name must match its folder, {name!r}, as a YAML string")
        if not isinstance(front.get("enabled", True), bool):
            raise ValueError("The enabled field must be true or false")
        self.write(f"{name}/SKILL.md", text)

    def save(self, name: str, *, description: str, body: str,
             author: str = "her") -> Skill:
        """Create or replace a skill. The name is the folder, so it is checked
        the way a folder must be — the desk sandbox would catch a `../` but not
        a name with a space in it, and a skill she cannot address by name later
        is worse than a refused write now."""
        name = (name or "").strip().lower().replace(" ", "-")
        if not SKILL_NAME_RE.match(name):
            raise ValueError(
                "a skill name is lowercase letters, digits and hyphens "
                f"(1-49 chars); {name!r} isn't one")
        if not (description or "").strip():
            raise ValueError("a skill needs a description — it is the only "
                             "part she reads before deciding to open it")
        existing = self.get(name)
        # Quoted, not pasted: the description is free text she writes, and a
        # bare `when they ask: set a timer` is a YAML mapping error — the
        # frontmatter then fails to parse, the description reads as empty and
        # `catalog()` drops the skill she has just been told was saved. A
        # ` #` truncated it the same way, silently.
        text = SKILL_TEMPLATE.format(
            name=name, description=_yaml_str(" ".join(description.split())),
            author=_yaml_str(author or (existing.author if existing else "her")),
            body=body.strip())
        self.write(f"{name}/SKILL.md", text)
        return self.get(name)

    def remove(self, name: str) -> bool:
        """Delete a skill folder and everything in it. Unlike `Workspace.delete`
        this one recurses, because a skill *is* its folder and leaving the
        supporting files behind would leave a half-skill nothing can name."""
        if not self._is_safe_folder_name(name):
            return False
        raw = self.root / name
        if raw.is_symlink():
            return False
        try:
            folder = self.resolve(name)
        except OutsideTheDesk:
            return False
        root = self.root.resolve()
        if folder == root or folder.parent != root or not folder.is_dir():
            return False
        shutil.rmtree(folder)
        return True
