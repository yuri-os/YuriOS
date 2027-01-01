"""The in-repo MCP server (SPEC §7.1–§7.2) — her hands, as a real server.

Run standalone (`python -m yurios.world.tools.server`) it speaks MCP over stdio; the
host spawns it exactly that way (client.py). Tests connect to the same server
object over an in-memory session — the contract is identical (SPEC §27).

The server is the *contract and audit point*: it validates arguments and returns
the structured result. Side effects that need her body or her voice — actually
scheduling the timer's announcement, actually starting the ambience — happen on
the **host** after the call returns (SPEC §7.5), because only the host owns the
stage and the clock. That split is not an implementation shortcut; it is the
shape Build #5 keeps when these same tools move behind a broker (→ ch. 19).
"""
from __future__ import annotations

import json
import re
import time
import uuid
from typing import Callable, Literal

import pydantic_core
from mcp.server.fastmcp import FastMCP

from yurios.forge.ratings import RATING_GUIDE
from yurios.characters.soulfiles import shape_complaint
from yurios.mind.knowledge import read_shelf
from yurios.mind.vaultio import MindVault
from yurios.mind.workspace import (DeskFull, OutsideTheDesk, SkillStore,
                                   SoulIsNotTheDesk, Workspace)

from .fetch import PageFetcher, build_fetcher, gist
from .guard import RESULT_LIMITS
from .search import SearchProvider, build_provider
from .spawn_env import ToolServerEnv

#: One page of a note, in characters of its text. The whole answer is held to
#: the guard's bound for the tool as well (`_wire`), so a page dense with
#: escapes comes back shorter rather than cut by the guard.
NOTE_READ_MAX_CHARS = 4_000
#: The whole `list_notes` answer, as FastMCP sends it — the guard's own bound,
#: so the guard never has to cut a listing (SPEC §7.3).
LIST_NOTES_MAX_CHARS = RESULT_LIMITS["list_notes"]

# The catalog lives in the *type*, not in prose: an annotated Literal becomes an
# `enum` in the tool's JSON schema, which is the only form of the list a model
# reliably obeys. A description that merely names the choices is a suggestion —
# she once invented a music track against one. Everything else derives from
# here, so the schema, the docstring and the error can never disagree.
GoalKind = Literal["task", "reach_out"]


#: The soul surfaces `propose_edit` will name. `MindVault.PROPOSABLE_SOUL`
#: rather than restated, so this list, a block's proposals and the queue's own
#: refusal (`SelfEdit.propose`) can never disagree about which files a proposal
#: may change (§23.2, §41.5).
PROPOSABLE = tuple(sorted(MindVault.PROPOSABLE_SOUL))


def _wire(payload: dict) -> str:
    """A tool's dict answer exactly as FastMCP sends it — indented JSON with
    the newlines and quotes escaped — which is what every bound downstream
    (the guard, a goal step) counts. Measuring anything else is how a page
    that fitted its own budget arrived cut."""
    return pydantic_core.to_json(payload, fallback=str, indent=2).decode()


def _largest(hi: int, ok: Callable[[int], bool]) -> int:
    """The largest `k` in `[0, hi]` with `ok(k)`, for an `ok` that only turns
    false as `k` grows; 0 when nothing above it does."""
    lo = 0
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if ok(mid):
            lo = mid
        else:
            hi = mid - 1
    return lo


def _fit(text: str, fits: Callable[[str, int, bool], bool], *,
         most: int) -> tuple[str, int, bool]:
    """The longest head of `text` that `fits`: whole lines, at most `most`
    characters of them, while any line fits at all — else the start of the
    first line. Returns the head, how many lines it holds, and whether its
    last one is only partly there.

    `fits(head, lines, partial)` is the caller's whole answer measured on the
    wire, so the bound holds for a page of quotes and newlines too, whose
    escapes can double its size."""
    lines = text.splitlines(keepends=True)
    n = size = 0
    while n < len(lines) and size + len(lines[n]) <= most:
        size += len(lines[n])
        n += 1
    n = _largest(n, lambda k: fits("".join(lines[:k]), k, False))
    if n or not lines:
        return "".join(lines[:n]), n, False
    first = lines[0]
    k = _largest(min(len(first), most), lambda k: fits(first[:k], 1, True))
    return first[:k], 1, True


def _notes_listing(files: list, desk_files: int, desk_bytes: int, *,
                   missing: bool = False) -> dict:
    """A `list_notes` payload that still names `count` if the Guard clips it.

    `mtime`/`dir` on every row used to blow the 600-char fact budget two
    files in, and because `files` led the object she never saw how many
    there were. Count first, path+bytes only, clip from the end so a
    truncated listing is still valid JSON (SPEC §7.3, §34.2) — measured as
    FastMCP sends it, because the compact form it used to be measured in is a
    third smaller, and the guard cut the rows `shown` said she had.
    """
    rows = [{"path": e.path, "bytes": e.bytes} for e in files]
    payload: dict = {
        "count": len(files),
        "shown": len(rows),
        "truncated": False,
        "desk_files": desk_files,
        "desk_bytes": desk_bytes,
        "files": rows,
    }
    if missing:
        payload["note"] = (
            "no folder by that name on your desk — paths look like "
            "diary/ or notes/. list_notes only sees workspace/.")
        return payload

    def compact(shown: list) -> str:
        return _wire({**payload, "shown": len(shown),
                      "truncated": len(shown) < len(rows), "files": shown})

    n = _largest(len(rows), lambda k: len(compact(rows[:k])) <= LIST_NOTES_MAX_CHARS)
    shown = rows[:n]
    payload["shown"] = len(shown)
    payload["truncated"] = len(shown) < len(rows)
    payload["files"] = shown
    return payload


def _line_range(lines: list[str], start_line: int, end_line: int) -> tuple[str, int, int]:
    """The asked-for lines, where they start, and how many there are in all."""
    count = len(lines)
    if start_line < 1:
        raise ValueError("start_line must be 1 or greater")
    if count and start_line > count:
        raise ValueError(f"start_line {start_line} is beyond the last line ({count})")
    if not count:
        return "", 0, 0
    last = count if end_line == 0 else min(end_line, count)
    if last < start_line:
        raise ValueError("end_line must be 0 or no smaller than start_line")
    return "".join(lines[start_line - 1:last]), start_line, count


def _note_page(path: str, text: str, first: int, count: int, **about: str) -> dict:
    """One page of a note, sized so the whole of it reaches her.

    Where she is comes before the text, and `next_start_line` says where the
    note goes on. Live, the page arrived cut inside its text with `end_line`
    after the cut, and with no line to read on from she deleted what she had
    read so the next read would start further in: 150 of an inbox document's
    206 lines, gone over two ticks (SPEC §34.2).

    `remaining` says the same thing in words. A number alone was not enough:
    asked how a 213-line note ends, she read to line 210, quoted line 209 as
    its last, and never took the three lines `next_start_line` pointed at."""
    def page(shown: str, lines: int, partial: bool) -> dict:
        end = first + lines - 1 if lines else 0
        more = bool(lines) and end < count
        body: dict = {"path": path, "start_line": first, "end_line": end,
                      "line_count": count,
                      "next_start_line": end + 1 if more else None,
                      "remaining": (
                          (f"line {count} comes after" if end + 1 == count
                           else f"lines {end + 1}–{count} come after")
                          + " this page — it is not where the note ends" if more
                          else f"none — line {count} is the note's last line"
                          if lines else "none"),
                      "truncated": len(shown) < len(text), **about}
        if partial:
            body["note"] = (f"line {first} is longer than one read; this is "
                            "only its start")
        return {**body, "text": shown}

    limit = RESULT_LIMITS["read_note"]
    shown, lines, partial = _fit(
        text, lambda *head: len(_wire(page(*head))) <= limit,
        most=NOTE_READ_MAX_CHARS)
    return page(shown, lines, partial)


_HEADING = re.compile(r"^#{1,6}\s+\S")


def _stacked_heading(before: str, after: str) -> str:
    """A heading a patch left stacked on a copy of itself, or "".

    Live, a `replace` carried the next heading along without the `find`
    reaching it, and the file came out with `## Manner` directly over
    `## Manner`. Only that shape is refused — the same heading twice with
    nothing but blank lines between — because it is never what anybody meant.
    A heading that recurs by design (a dated entry per note) sits over its own
    text and passes; doubling one `soul.yaml` points at is the shape check's.
    """
    def stacked(text: str) -> list[str]:
        out: list[str] = []
        last = ""
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            if _HEADING.match(line) and line == last:
                out.append(line)
            last = line if _HEADING.match(line) else ""
        return out

    was = stacked(before)
    for heading in stacked(after):
        if heading in was:
            was.remove(heading)
        else:
            return heading
    return ""


def _skill_page(skill) -> dict:
    """A skill's instructions, whole if they fit the guard's bound for
    `read_skill`, else their head and `truncated` saying so. A skill is read
    in full or not at all — that is what `read_skill` is for — so the bound is
    generous, but it is held here rather than by the guard's cut, which used
    to land inside the instructions and take the rest of the answer with it."""
    def page(shown: str, _lines: int = 0, _partial: bool = False) -> dict:
        return {"name": skill.name, "description": skill.description,
                "files": skill.files, "truncated": len(shown) < len(skill.body),
                "instructions": shown}

    limit = RESULT_LIMITS["read_skill"]
    shown, _, _ = _fit(skill.body, lambda *head: len(_wire(page(*head))) <= limit,
                       most=limit)
    return page(shown)


def build_server(*, max_minutes: float | None = None,
                 selfies: bool | None = None,
                 search: SearchProvider | None = None,
                 fetcher: PageFetcher | None = None,
                 results: int | None = None,
                 max_pages: int | None = None,
                  workspace: "Workspace | None" = None,
                  skills: "SkillStore | None" = None,
                  selfedit: bool | None = None,
                  goals: bool | None = None,
                  world: bool | None = None,
                  blocks: bool | None = None,
                  settings: ToolServerEnv | None = None) -> FastMCP:
    """Build the FastMCP server. Args are the test seams; `python -m` reads env.

    Every setting that crosses the spawn boundary is read once, here, through
    `ToolServerEnv` — what each key is called, what type it is and what it means
    when it is absent all live in `spawn_env.py`, beside the encoder the host
    writes it with. Name an env key in this module and the two sides of the
    wire can start disagreeing again, so `tests/test_spawn_env.py` refuses one.
    """
    env = ToolServerEnv.from_environ() if settings is None else settings
    max_minutes = max_minutes if max_minutes is not None else env.timer_max_minutes
    if selfies is None:                        # off = not advertised at all (§7.6)
        selfies = env.selfies
    results = results if results is not None else env.search_results
    max_pages = max_pages if max_pages is not None else env.research_max_pages
    # The web hands go together or not at all (§7.7): searching with no way to
    # read what you found is half a capability, and `research` is the two of
    # them in sequence. SEARCH_BACKEND=off is the SELFIE_BACKEND=off rule —
    # `list_tools` simply doesn't mention them.
    if search is None:
        search = build_provider(
            env.search_backend, base_url=env.searxng_url,
            language=env.search_language, safesearch=env.search_safesearch)
    if fetcher is None and search is not None:
        fetcher = build_fetcher(
            "fake" if env.search_backend == "fake" else "http",
            timeout=env.fetch_timeout_s, max_bytes=env.fetch_max_bytes)
    # Her desk and her skills (§34.2). This process has no runtime and no
    # config object — a path is the entire wiring, and no path means the tools
    # are not advertised at all, the SELFIE_BACKEND=off rule again. The host
    # passes VAULT_DIR only for the character whose server this is, so one
    # character's hands can never reach another's desk: the sandbox's root is
    # decided at spawn time, not by an argument the model gets to write.
    #
    # …and it is also the root the manifest her rewrites are held against. No
    # VAULT_DIR means no shape check: this process cannot invent one, and a
    # refusal it cannot justify would be worse than the host's own check alone.
    vault_dir = env.vault_path
    if workspace is None and vault_dir is not None and env.workspace:
        workspace = Workspace(vault_dir / "workspace")
    if skills is None and vault_dir is not None and env.skills:
        skills = SkillStore(vault_dir / "skills")
    # The self-edit door (§23). Off means unadvertised, the SELFIE_BACKEND=off
    # rule once more — and it is off unless the host says otherwise, because
    # the queue this writes into is only *read* where the mind is running.
    if selfedit is None:
        selfedit = env.selfedit
    if goals is None:
        goals = env.goals
    if world is None:
        world = env.world
    if blocks is None:
        blocks = env.blocks

    mcp = FastMCP("world-companion-tools")

    @mcp.tool(description=(
        "Set a countdown timer. `minutes` must be in (0, "
        f"{max_minutes:g}]; `label` is what the timer is for "
        '("tea", "the oven") and is spoken back when it finishes. '
        "When setting this timer finishes an open standing goal, pass its exact "
        "`goal_id` from WHAT YOU'RE WORKING ON and set `completes_goal`=true; use "
        "those only when this successful call satisfies the entire goal."))
    def set_timer(minutes: float, label: str = "", goal_id: str = "",
                  completes_goal: bool = False) -> dict:
        if minutes > max_minutes > 0:
            # Live, a 3-day "water the basil" timer was refused with the bound
            # alone, twice, and she worked round it with a daily "basil tick".
            # A refusal says what to do instead.
            further = ("file it with `create_goal` (kind `reach_out`) and say "
                       "when in its text" if goals else
                       "a timer cannot hold it")
            raise ValueError(
                f"a timer runs at most {max_minutes:g} minutes "
                f"({max_minutes / 60:g} hours) — for a reminder further off, "
                f"{further}")
        if not (0 < minutes <= max_minutes):
            raise ValueError(f"minutes must be in (0, {max_minutes:g}]")
        if completes_goal and not goal_id.strip():
            raise ValueError("completes_goal requires the standing goal_id")
        seconds = round(minutes * 60)
        return {"id": uuid.uuid4().hex[:8], "label": label or "your timer",
                "seconds": seconds, "due": time.time() + seconds,
                "goal_id": goal_id.strip() or None,
                "completes_goal": bool(completes_goal)}

    # The other half of the countdown (SPEC §7.5). This process never saw the
    # board — the host owns it — so the contract is only "which one"; the host
    # finds it, takes it off, and hands her back what it actually cancelled.
    @mcp.tool(description=(
        "Cancel a countdown timer that is still running, when the user asks to "
        "stop, clear or cancel one. `timer` is its id or its label as shown in "
        "\"Timers you have running\"; leave it empty when only one is running. "
        "Never just say a timer is cancelled without calling this."))
    def cancel_timer(timer: str = "") -> dict:
        ref = " ".join((timer or "").split())
        if len(ref) > 200:
            raise ValueError("timer must be an id or a label, 200 characters or fewer")
        return {"status": "ready", "timer": ref}

    if goals:

        @mcp.tool(description=(
            "Create a real standing goal in the authoritative goal list. Use this "
            "when the user explicitly asks to set, create, add, or file a goal. "
            "`text` is the concise outcome to work toward; `kind` is `task` for "
            "work or `reach_out` when telling the user is the whole outcome. The "
            "host assigns and returns the exact goal id. Never substitute "
            "`write_note`: files under workspace/goals are working notes and do "
            "not appear in the standing Goals view."))
        def create_goal(text: str, kind: GoalKind = "task") -> dict:
            text = " ".join((text or "").split())
            if not text:
                raise ValueError("text must say what the standing goal is")
            if len(text) > 200:
                raise ValueError("text must be 200 characters or fewer")
            if "|" in text:
                raise ValueError("text cannot contain the goal field separator |")
            return {"status": "ready", "text": text, "kind": kind}

        # A picture she already made, put into the conversation (SPEC §18.2a).
        # Nothing is rendered: the goal or the gallery holds the photo, and the
        # host — which owns the GoalStore and the chat — posts it.
        @mcp.tool(description=(
            "Show the user a picture you already made that they haven't seen. "
            "Pass exactly one of: `goal_id`, for a goal WHAT YOU'RE WORKING ON "
            "marks as already taken (the goal is then done), or `picture_id`, "
            "for one listed under PICTURES YOU HAVEN'T SENT. It appears in the "
            "chat as you answer; never use `take_selfie` or `show_picture` to "
            "make it again."))
        def show_held_picture(goal_id: str = "", picture_id: str = "") -> dict:
            goal_id, picture_id = goal_id.strip(), picture_id.strip()
            if bool(goal_id) == bool(picture_id):
                raise ValueError("pass exactly one: goal_id (the goal holding the "
                                 "picture) or picture_id (from PICTURES YOU "
                                 "HAVEN'T SENT)")
            return {"status": "ready", "goal_id": goal_id,
                    "picture_id": picture_id}

    if search is not None and fetcher is not None:
        # The web (SPEC §7.7). Three hands that go together: find it, read it,
        # or go away and find out about it properly.

        @mcp.tool()
        async def web_search(query: str, k: int = 0) -> dict:
            """Search the web and get back a handful of titles, links and
            snippets. Use it when you need something you don't know or that
            changed recently — news, a fact you're unsure of, what a thing
            actually is. `query` is what you'd type into a search box: the words
            that matter, not a sentence. `k` is a plain NUMBER and nothing else:
            how many results you want back — leave it out for the usual handful.
            The snippets are short on purpose: if one of them is the answer, say
            it; if you need what the page actually says, follow it with
            `read_page` on the url."""
            rows = await search.search(query, k if 0 < k <= results else results)
            if not rows:
                return {"query": query, "results": [],
                        "note": "nothing came back for that"}
            return {"query": query, "results": rows}

        @mcp.tool()
        async def read_page(url: str) -> dict:
            """Read one web page and get back what it actually says. `url` must
            be a real link — one from `web_search`, or one you were given. You
            get a short opening extract to speak to; the whole page is kept on
            your shelf afterwards, so you can recall it later without reading it
            again. Pages that aren't text, and anything on this machine's own
            network, can't be read."""
            page = await fetcher.fetch(url)
            text = page.get("text") or ""
            if not text.strip():
                raise ValueError(f"{url} had no readable text on it")
            # `text` is the WHOLE page and `gist` is the part she speaks to.
            # This works because world/brain.py `_execute` keeps the untruncated
            # result for host realisation and truncates only the copy the model
            # and the audit line see — so the shelf gets the page, the turn gets
            # 400 characters, and neither has to know about the other.
            return {"url": page.get("url") or url,
                    "title": page.get("title") or url,
                    "gist": gist(text),
                    "chars": len(text),
                    "text": text,
                    "status": "read"}

        @mcp.tool(description=(
            "Go and find out about something properly — several searches' "
            "worth of reading, shelved so you keep it. Use this instead of "
            "`web_search` when the answer is going to take more than one page: "
            "\"what's the current state of X\", \"read up on Y for me\". "
            "`topic` is the whole thing you want to know, in one line and in "
            "your own words — put every angle you care about in there, because "
            "it is the only place they fit. `depth` is a plain NUMBER and "
            f"nothing else: how many pages to read, 1 to {max_pages}. Leave it "
            f"out to read the configured maximum ({max_pages}); use 1 when you "
            "want it quick. It takes a while, so it happens in the background: "
            "this answers immediately and what you found arrives in the chat "
            "when it's done. Say you're looking into it and carry on talking — "
            "never call it twice for the same topic, and never wait for it."))
        async def research(topic: str, depth: int = max_pages) -> dict:
            """Go and find out about something properly — several searches'
            worth of reading, shelved so you keep it. Use this instead of
            `web_search` when the answer is going to take more than one page:
            "what's the current state of X", "read up on Y for me". `topic` is
            the whole thing you want to know, in one line and in your own words
            — put every angle you care about in there, because it is the only
            place they fit. `depth` is a plain NUMBER and nothing else: how many
            pages to read, 1 to the configured maximum. Leave it out for the
            configured maximum, or use 1 when you want it quick. It takes a while,
            so it happens in the background:
            this answers immediately and what you found arrives in the chat when
            it's done. Say you're looking into it and carry on talking — never
            call it twice for the same topic, and never wait for it."""
            topic = (topic or "").strip()
            if not topic:
                raise ValueError("topic must say what to look into")
            # Nothing here touches the network. A search plus three fetches plus
            # three embeddings is 20+ seconds and TOOL_TIMEOUT_S is 10; the work
            # belongs off-turn on the host (§7.6's start-don't-await rule, and
            # world/research.py is where it lands).
            return {"id": uuid.uuid4().hex[:8],
                    "topic": topic,
                    "depth": max(1, min(int(depth or max_pages), max_pages)),
                    "kind": "research",
                    "status": "started",
                    "note": "what you find will appear in the chat shortly — "
                            "no need to wait for it, and no need to ask again"}

    if selfies:
        # Her camera (SPEC §7.6). The server is the contract point only: it
        # carries the ask and answers "started" — the render, the file, and the
        # chat message happen on the host (§7.5), because a 10–30 s generation
        # must not sit inside the turn (start-don't-await). The description is
        # BUILT from the library so the choices the model sees can never drift
        # from the yaml — and it names the pass-through explicitly: the library
        # is a starting point, not a limit, and this tool refuses nothing
        # (→ ch. 11: the engine takes no enforcement posture; what renders is
        # the backend's call, never the contract's). The book is the SAME one
        # the host renders from — overlay included (world/selfies.py) — so the
        # choices she sees can never drift from what the forge would compose.
        from ..selfies import book_path
        from yurios.forge import SelfieBook
        overlays = [env.selfie_templates_extra] if env.selfie_templates_extra else []
        # …base included: a character with her own library (SELFIE_TEMPLATES,
        # → characters/selfiebook.py) replaces the shipped book, and the tool
        # description has to name *her* rows or she is offered scenes her
        # camera would never compose.
        book = SelfieBook.load(book_path(env.selfie_templates), overlays=overlays)
        desc = ("Take a selfie. Describe what is visible in your own words in `look`. "
                "Use positive terms and put exclusions in `avoid`. "
                f"{RATING_GUIDE} Pass it in `rating` separately. "
                "Leave unused fields empty. With `look`, ordinary presets are ignored, "
                "pinned keys and free text stay. Only set `style` for a requested medium. "
                "Copy the medium directly. For a translation or repeat, quote the current "
                "request in `style_request` (e.g. 'same style'). Use `mode` minimal to omit "
                "house wording. Optional keys or phrases: "
                f"`scene` ({', '.join(sorted(book.scenes))}); "
                f"`framing` ({', '.join(sorted(book.framings))}); "
                f"`lighting` ({', '.join(sorted(book.lighting))}); "
                f"`mood` ({', '.join(sorted(book.moods))}); "
                f"`wardrobe` ({', '.join(sorted(book.wardrobe))}). "
                "One call is one photo. If this photo "
                "wholly satisfies an open standing goal, pass its exact `goal_id` "
                "from WHAT YOU'RE WORKING ON with `completes_goal`=true (the goal "
                "closes only after the render succeeds and lands)."
                + (f" {book.tool_hint}" if book.tool_hint else ""))

        @mcp.tool(description=desc)
        def take_selfie(look: str = "", scene: str = "", mood: str = "",
                        wardrobe: str = "", framing: str = "",
                        lighting: str = "", avoid: str = "", style: str = "",
                        rating: str = "", mode: Literal["auto", "minimal"] = "auto",
                        style_request: str = "",
                        goal_id: str = "", completes_goal: bool = False) -> dict:
            # Everything passes through: `look` verbatim, named template keys
            # from the library, anything else as her own words
            # (forge/templates.py — no off-menu refusal). Empty slots stay empty
            # rather than being rotated in behind her back, and presets filled
            # in beside a `look` don't get to argue with it.
            slots = book.freestyle(look, {
                "scene": scene, "mood": mood, "wardrobe": wardrobe,
                "framing": framing, "lighting": lighting})
            if completes_goal and not goal_id.strip():
                raise ValueError("completes_goal requires the standing goal_id")
            return {"id": uuid.uuid4().hex[:8],
                    "look": look or None,
                    **{slot: value or None for slot, value in slots.items()},
                    "style": style or None, "mode": mode, "rating": rating.strip() or None,
                    "avoid": avoid or None,
                    "goal_id": goal_id.strip() or None,
                    "completes_goal": bool(completes_goal),
                    "kind": "selfie",
                    "status": "started",
                    "note": "the photo will appear in the chat shortly — "
                            "no need to wait for it, and no need to ask again"}

        # The same camera, pointed away from herself (§7.6). `take_selfie` can
        # only ever answer "here is a picture of me", and a companion who is
        # describing the street below, or a sketch she made, or the thing she
        # keeps meaning to show you, has nothing to send. This is the other half
        # of that: no library, no slots, no rotation — the subject is whatever
        # she writes, because there is no menu that could anticipate it.
        @mcp.tool()
        def show_picture(subject: str, avoid: str = "") -> dict:
            """Share a picture of something that ISN'T you — what you're looking
            at, a place, an object, a drawing you made, anything you're
            describing and would rather show. It appears in the chat a few
            moments later. `subject` is the whole picture in your own words,
            written the way you'd describe a photo rather than as keywords —
            there are no options and nothing is chosen for you, so say as much
            as you want about the thing, the light, the angle, the background.
            You are not in this one; use `take_selfie` for pictures of yourself.
            `avoid` is anything you specifically don't want in the shot. One call
            is one picture — it is already on its way when this answers, so never
            call it twice for the same picture."""
            if not subject.strip():
                raise ValueError("subject must say what the picture is of")
            return {"id": uuid.uuid4().hex[:8],
                    "kind": "picture",
                    "subject": subject.strip(),
                    "avoid": avoid.strip() or None,
                    "status": "started",
                    "note": "the picture will appear in the chat shortly — "
                            "no need to wait for it, and no need to ask again"}

    # --- her desk (SPEC §34.2) ------------------------------------------------
    # The only hands that write inside the Vault. Everything they can reach is
    # under `workspace/`, and `Workspace.resolve` is the single place that is
    # enforced — these wrappers translate its two refusals into a sentence the
    # model can act on, and otherwise get out of the way.

    def _refusal(exc: Exception) -> ValueError:
        """A sandbox refusal as something she can read and correct.

        Deliberately says what to do instead. "denied" teaches nothing and she
        will try the same path again next turn; "use a path like notes/x.md"
        ends the loop.
        """
        if isinstance(exc, SoulIsNotTheDesk):
            return ValueError(exc.reason)       # already says what to do instead
        if isinstance(exc, OutsideTheDesk):
            return ValueError(
                f"{exc.reason}. Paths are relative to your workspace, like "
                '"notes/paddleboards.md" — no leading slash, no "..", '
                "no names starting with a dot.")
        return ValueError(str(exc))

    # Her soul files, read-only, by `read_note("soul/PERSONA.md")` (§23).
    # `propose_edit` wants the file as it will be, and live she had no way to
    # see the file as it is: the prompt carries a few of its lines, the desk
    # carries none, so she proposed `"content": "..."` and gave up. Readable
    # whenever the self-edit door is open — the constitution too, since "you
    # can read every limit you run under" is its own promise. Only the fixed
    # names are opened; nothing she writes picks a path under the Vault.
    soul_readable = (set(PROPOSABLE) | {"CONSTITUTION.md"}
                     if selfedit and vault_dir is not None else set())

    def _soul_lines(path: str, start_line: int, end_line: int):
        rel = (path or "").strip().replace("\\", "/").lstrip("/")
        if not rel.lower().startswith("soul/"):
            return None
        if not soul_readable or vault_dir is None:
            return None
        name = rel.split("/", 1)[1]
        if name not in soul_readable:
            raise ValueError(f"soul files you can read: "
                             f"{', '.join('soul/' + n for n in sorted(soul_readable))}")
        try:
            lines = (vault_dir / "soul" / name).read_text(
                encoding="utf-8").splitlines(keepends=True)
        except FileNotFoundError:
            raise ValueError(f"soul/{name} does not exist yet") from None
        return _line_range(lines, start_line, end_line)

    # A text she has read, by the name it is cited with under WHAT YOU'VE READ
    # (§20.2). Asked to read something aloud she reached for "parish-news.md",
    # was told her desk had no such note, and said it was gone.
    def _shelf_page(path: str, start_line: int, end_line: int) -> dict | None:
        rel = (path or "").strip().replace("\\", "/").removeprefix("knowledge/reference/")
        found = read_shelf(vault_dir, rel) if vault_dir is not None else None
        if found is None:
            return None
        doc, text = found
        return _note_page(doc, *_line_range(text.splitlines(keepends=True), start_line, end_line),
                          shelf="a text you have read and kept, not a note of yours")

    if workspace is not None or soul_readable:

        @mcp.tool()
        def read_note(path: str, start_line: int = 1, end_line: int = 0) -> dict:
            """Read one of your own notes back. `path` is what `list_notes`
            showed you, like "research/paddleboards.md". For a guessed path,
            first use `list_notes` with its folder to find what exists. A
            known path can be read directly. `start_line` is a
            1-based first line; `end_line` is an inclusive last line, or 0 for
            the rest of the note. A long note comes back one page at a time:
            when `next_start_line` is a number, read again with that as
            `start_line` for the rest — never edit a note to get further
            through it. Line ranges are also how to look at one part of a long
            note before editing it. Your own soul files read the same way,
            read-only: "soul/PERSONA.md" and the rest — read one before
            `propose_edit` so you change what is really there. A text cited
            under WHAT YOU'VE READ opens by its file name, read-only. When the
            desk is off, only these and soul files are available."""
            # "0 for the rest" is how `end_line` reads, so a 0 start is the
            # same guess about the other end: the first line (SPEC §34.2).
            if start_line == 0:
                start_line = 1
            soul = _soul_lines(path, start_line, end_line)
            if soul is not None:
                return _note_page(path, *soul)
            if workspace is None:
                if (page := _shelf_page(path, start_line, end_line)) is not None:
                    return page
                raise ValueError('the desk is off — read a soul file like "soul/PERSONA.md"')
            try:
                text, first, _last, count = workspace.read_lines(
                    path, start_line=start_line, end_line=end_line)
            except FileNotFoundError:
                # Her own note of a name comes first.
                if (page := _shelf_page(path, start_line, end_line)) is not None:
                    return page
                raise ValueError(f"nothing on your desk at {path} — "
                                 + _elsewhere(path)) from None
            except (OutsideTheDesk, ValueError) as e:
                raise _refusal(e) from None
            return _note_page(path, text, first, count)

        def _elsewhere(path: str) -> str:
            """Where a missing note might be instead. `notes/PERSONA.md` and
            a bare `PERSONA.md` were both tried live for `soul/PERSONA.md`,
            and the answer pointed only at `list_notes`, which never lists
            soul files."""
            name = (path or "").replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
            if name in soul_readable and vault_dir is not None:
                return f'did you mean "soul/{name}"? Your soul files read there'
            if vault_dir is not None and read_shelf(vault_dir, name) is not None:
                return f'did you mean "{name}"? That is a text on your shelf'
            return "`list_notes` shows what is there"

    if workspace is not None:

        @mcp.tool()
        def list_notes(folder: str = "") -> dict:
            """List what's on your desk — the notes and drafts you've written
            for yourself. `folder` narrows it to one subfolder ("diary"),
            or leave it out for everything. You get paths and sizes, not
            contents; `read_note` opens one. This is workspace/ only: kept
            memory is not a desk folder."""
            count, total = workspace.usage()
            if folder:
                try:
                    target = workspace.resolve(folder)
                except OutsideTheDesk as e:
                    raise _refusal(e) from None
                if not target.is_dir():
                    return _notes_listing([], count, total, missing=True)
                try:
                    entries = workspace.list(folder)
                except OutsideTheDesk as e:
                    raise _refusal(e) from None
            else:
                entries = workspace.list()
            files = [e for e in entries if not e.is_dir]
            return _notes_listing(files, count, total)

        @mcp.tool()
        def write_note(path: str, text: str) -> dict:
            """Write something down for yourself and keep it. Use this whenever
            a thought needs to outlive the conversation — what you found while
            reading, a draft you're not ready to say, the state of something
            you're working through. `path` names the file, relative to your
            workspace, ending in .md ("research/paddleboards.md"); subfolders
            are made for you. `text` REPLACES the whole file, so read it first
            if you mean to add to it — or use `append_note`, which doesn't.
            This is your own space: you don't need permission and you don't need
            to mention it out loud. This does NOT create a standing goal, even
            when `path` starts with goals/; use `create_goal` when the user asks
            to set or add a goal. Nor is it how you remember the user: what they
            tell you about themselves and how they want you to be is filed for
            you on its own, into the WHO YOU ARE TO HER block you read every
            turn — a note about them is a copy that never reaches it."""
            try:
                entry = workspace.write(path, text)
            except (OutsideTheDesk, DeskFull) as e:
                raise _refusal(e) from None
            return {"path": entry.path, "bytes": entry.bytes, "wrote": True}

        @mcp.tool()
        def append_note(path: str, text: str) -> dict:
            """Add to the end of one of your notes without rewriting it — the
            right call for a running log, a list you keep adding to, or one more
            thought on something you already wrote. `path` is the note, the same
            way `write_note` takes it; `text` is what goes on the end. Creates
            the file if it isn't there yet. Not for facts about the user or
            their feedback on you — those are remembered for you on their own
            (see `write_note`)."""
            try:
                entry = workspace.append(path, text)
            except (OutsideTheDesk, DeskFull) as e:
                raise _refusal(e) from None
            return {"path": entry.path, "bytes": entry.bytes, "appended": True}

        @mcp.tool()
        def edit_note(path: str, new_text: str, old_text: str = "",
                      start_line: int = 0, end_line: int = 0) -> dict:
            """Change one passage in an existing note without rewriting all of
            it. `path` names the note to change. For exact-text editing,
            `old_text` is a non-empty passage copied from the note that occurs
            once, and `new_text` replaces it. An empty `new_text` deletes the
            matched text; if that exact block repeats, the later copy is deleted.
            For a repeated block you need to replace, leave `old_text` empty and
            give its 1-based inclusive `start_line` and `end_line`; `new_text`
            replaces that range. Use `read_note` first."""
            try:
                if old_text:
                    if start_line or end_line:
                        raise ValueError("use either old_text or a line range, not both")
                    entry = workspace.edit(path, old_text, new_text)
                else:
                    if not start_line or not end_line:
                        raise ValueError("provide old_text or both start_line and end_line")
                    entry = workspace.edit_lines(
                        path, start_line=start_line, end_line=end_line,
                        new_text=new_text)
            except (OutsideTheDesk, DeskFull, FileNotFoundError, ValueError) as e:
                raise _refusal(e) from None
            return {"path": entry.path, "bytes": entry.bytes, "edited": True}

        @mcp.tool()
        def count_note_lines(path: str) -> dict:
            """Count the lines in one note before choosing an edit range. `path`
            names the note. `read_note` also returns this count with its text,
            so use this only when you need the count without the contents."""
            try:
                return {"path": path, "lines": workspace.line_count(path)}
            except FileNotFoundError:
                raise ValueError(f"nothing on your desk at {path}") from None
            except OutsideTheDesk as e:
                raise _refusal(e) from None

        @mcp.tool()
        def delete_note(path: str) -> dict:
            """Throw away one of your notes. `path` is the one to remove — only
            files you wrote, only one at a time. It is gone for good: your desk
            is not kept in your Vault's history, so nothing can bring it back."""
            try:
                gone = workspace.delete(path)
            except OutsideTheDesk as e:
                raise _refusal(e) from None
            return {"path": path, "deleted": gone,
                    "note": "" if gone else "there was nothing there"}

    if skills is not None:

        @mcp.tool()
        def read_skill(name: str) -> dict:
            """Open one of your skills and get the actual instructions. `name`
            is the skill, as the SKILLS list in your context names it — that
            list gives you names and one line each on when to reach for them,
            and this is how you get the rest. Read the skill BEFORE following
            it: the one-liner is not the method."""
            skill = skills.get(name)
            if skill is None:
                have = ", ".join(skills.names()) or "none yet"
                raise ValueError(f"you have no skill called {name!r} (you have: {have})")
            return _skill_page(skill)

        @mcp.tool()
        def write_skill(name: str, description: str, instructions: str) -> dict:
            """Write down how to do something, so you still know it next month.
            Use this when you've worked out a way of doing something that took
            effort to get right and will come up again — not for one-off facts,
            which belong in a note or in memory.

            `name` is lowercase-with-hyphens ("tea-timer"). `description` is the
            most important field and the only one you'll see later without
            opening the skill: write it as WHEN TO REACH FOR THIS, not as a
            title — "when they ask to be woken for something in the oven", not
            "timer skill". `instructions` is the method itself, written to
            yourself. Writing a skill that already exists replaces it."""
            try:
                skill = skills.save(name, description=description,
                                    body=instructions, author="her")
            except (OutsideTheDesk, DeskFull) as e:
                raise _refusal(e) from None
            # a ValueError from `save` (a bad name, a missing description) is
            # already written to be read by her; let it through as it is
            return {"name": skill.name, "description": skill.description,
                    "saved": True}

        @mcp.tool()
        def delete_skill(name: str) -> dict:
            """Forget how to do something on purpose. `name` is the skill to
            remove — one you no longer want, or one that turned out to be
            wrong."""
            return {"name": name, "deleted": skills.remove(name)}

    # --- the self-edit door (SPEC §23) ----------------------------------------
    # The one hand that reaches at her own identity, and the only one whose
    # result is "asked", not "done". Everything about it is the §7.5 split: the
    # server validates the surface and returns the contract, and the *host*
    # runs `SelfEdit.propose()` — because the queue, the approval UI, the
    # journal line and the git commit all live where the mind does.

    if selfedit:

        @mcp.tool(description=(
            "Propose a change to one of your own soul files — the editable "
            "half of who you are. Use it when something in there has stopped "
            "being true: a manner you have grown out of, a note about "
            "yourself worth keeping, a scene that no longer matches the room. "
            "`surface` is one of exactly these: "
            + ", ".join(PROPOSABLE)
            + ". Read it first with read_note (path \"soul/PERSONA.md\" and so "
              "on). To change part of it, give `find` — text copied exactly "
              "from the file, appearing in it once — and `replace`, what it "
              "becomes (empty to delete it). To rewrite the whole file "
              "instead, give `content`, the COMPLETE new text. `reason` is "
              "one sentence saying why, in your own "
              "words; it is what gets shown when the change is reviewed. "
              "Nothing takes effect when you call this: a proposal is queued "
              "for approval, and you will be told when it is decided. Your "
              "constitution is not on the list and never will be — you can "
              "read every limit you run under, and you do not hold the pen "
              "that rewrites them."))
        def propose_edit(surface: str, reason: str, content: str = "",
                         find: str = "", replace: str = "") -> dict:
            name = (surface or "").strip().replace("\\", "/").split("/")[-1]
            if name == "CONSTITUTION.md":
                raise ValueError(
                    "your constitution is read-only, even to you — propose the "
                    "change to PERSONA.md or NOTES.md instead, or say it out "
                    "loud and let it be decided by a person")
            if name not in PROPOSABLE:
                raise ValueError(
                    f"{surface!r} is not a soul file you can propose against. "
                    f"Pick one of: {', '.join(PROPOSABLE)}")
            if find and (content or "").strip():
                raise ValueError(
                    "give either `find` + `replace` (change one part) or "
                    "`content` (the whole new file), not both")
            if find:
                # A patch, realised here into the whole file the host and the
                # shape check both expect — so a 77-line persona is not
                # retyped (and half-lost) to change one sentence.
                if vault_dir is None:
                    raise ValueError("`find` needs the file, and this server "
                                     "has no vault — send `content` instead")
                try:
                    current = (vault_dir / "soul" / name).read_text(encoding="utf-8")
                except FileNotFoundError:
                    raise ValueError(f"soul/{name} does not exist yet — send "
                                     "`content` to write it whole") from None
                hits = current.count(find)
                if hits != 1:
                    raise ValueError(
                        (f"`find` is not in soul/{name}" if not hits else
                         f"`find` appears {hits} times in soul/{name}; include "
                         "more of the surrounding text so it appears once")
                        + f" — read_note(\"soul/{name}\") shows the exact text")
                content = current.replace(find, replace or "", 1)
                doubled = _stacked_heading(current, content)
                if doubled:
                    raise ValueError(
                        f"that would leave {doubled!r} in soul/{name} twice in a "
                        "row — the file already has it right beside your `find`. "
                        "Leave headings out of `replace` unless `find` "
                        "includes them too")
            if not (content or "").strip():
                raise ValueError(
                    "`content` is the whole new file, and an empty one would "
                    "erase it — read the file first if you meant to edit it")
            if not (reason or "").strip():
                raise ValueError(
                    "say why in `reason` — an unexplained proposal cannot be "
                    "reviewed, only guessed at")
            # A soul file is not free prose: `soul.yaml` points into it by
            # heading and by frontmatter key, and one that stops answering
            # those stops her *booting*. Refused here rather than at the host,
            # so she is told what she dropped while she is still in the turn and
            # can fix it — the §7.5 rule that the answering side must answer
            # honestly, not queue something the realising side will drop.
            if vault_dir is not None:
                complaint = shape_complaint(vault_dir / "soul", name, content)
                if complaint:
                    raise ValueError(complaint)
            # What she reads first, because the guard keeps 600 characters of
            # this and `content` is her whole file: "queued" must not be the
            # part that is cut. `content` goes last, for the host, which reads
            # the untruncated answer (§7.5); `patch` rides along so the queue
            # can apply it again to the file as it is when it is ruled on.
            out: dict = {"status": "proposed", "surface": f"soul/{name}",
                         # She should be able to say which of the two happened
                         # without waiting for the host: the classification is
                         # a rule, not a judgement (mind/selfedit.py `classify`).
                         "queued": True, "risk": "high",
                         "reason": reason.strip(), "chars": len(content)}
            if find:
                out["patch"] = {"find": find, "replace": replace or ""}
            out["content"] = content
            return out

    # --- embodied 3D world hands (SPEC §7.1, §7.5, §40.8) --------------------
    # Pure validation + structured contracts, ZERO Node or HTTP calls. The host
    # (`world/brain.py`) dispatches action intents in-process over `host-v1`
    # (start-don't-await, outcomes returning as `intent_outcome` signals) and
    # hydrates `world_look_around` synchronously from `WorldModelStore`.

    if world:

        @mcp.tool(description=(
            "Walk or take the lift to a place in your simulated World. `place` "
            "can be a unit id (e.g. 'unit-21a'), a semantic spot in your room "
            "('window', 'desk', 'bed', 'seat', 'door'), 'home', a floor/lift "
            "stop ('lobby', 'roof', 'floor 21'), or a named landmark. Starts "
            "the movement in the world; you will learn whether you arrived or "
            "were blocked."))
        def world_go_to(place: str) -> dict:
            clean = " ".join(str(place or "").split())
            if not clean:
                raise ValueError("`place` is required — name a room, unit, or anchor (e.g. 'window', 'home', 'unit-21a')")
            if len(clean) > 128:
                raise ValueError("`place` must be at most 128 characters")
            intent_id = f"w-{uuid.uuid4().hex[:8]}"
            kind = "goHome" if clean.lower() == "home" else "moveTo"
            out: dict = {"status": "queued", "intent_id": intent_id, "kind": kind,
                         "target": clean}
            return out

        @mcp.tool(description=(
            "Walk over to someone in your simulated World so you are near them. "
            "`person` is their name or id (e.g. 'user', 'player', or another "
            "resident's name). Starts the approach; you will learn when you "
            "arrive or if they are unreachable."))
        def world_approach(person: str) -> dict:
            clean = " ".join(str(person or "").split())
            if not clean:
                raise ValueError("`person` is required — name who you want to walk over to")
            if len(clean) > 128:
                raise ValueError("`person` must be at most 128 characters")
            return {"status": "queued", "intent_id": f"w-{uuid.uuid4().hex[:8]}",
                    "kind": "approach", "target": clean}

        @mcp.tool(description=(
            "Interact with an object in your simulated World. `object` is the "
            "object's id or label as seen via `world_look_around`; `verb` is "
            "the action to take (defaults to 'use'). Starts the interaction; "
            "you will learn whether it succeeded or was blocked."))
        def world_use(object: str, verb: str = "use") -> dict:
            target = " ".join(str(object or "").split())
            action = " ".join(str(verb or "use").split())
            if not target:
                raise ValueError("`object` is required — name the object to interact with")
            if len(target) > 128:
                raise ValueError("`object` must be at most 128 characters")
            if not action or len(action) > 64:
                raise ValueError("`verb` must be 1–64 characters")
            return {"status": "queued", "intent_id": f"w-{uuid.uuid4().hex[:8]}",
                    "kind": "interact", "target": target, "verb": action}

        @mcp.tool(description=(
            "Look around your current surroundings in your simulated World and "
            "return where you are (building, floor, unit, weather), who is "
            "nearby, nearby objects/anchors, and what actions are available."))
        def world_look_around() -> dict:
            return {"status": "query", "kind": "look_around"}

    # --- her blocks (SPEC §41.6) ----------------------------------------------
    # The §7.5 split again: this side validates the whole folder with the
    # runner's own validator and says what it would do; the host installs a
    # desk-only block at once and queues one that reaches who she is, because
    # the queue, the journal line and the commit live where the mind does.

    if blocks and vault_dir is not None:
        from yurios import blocks as blockstore
        from yurios.blocks.spec import BlockError, NAME_RE, owner_approval_reasons

        def block_author(name: str) -> str:
            if not isinstance(name, str) or not NAME_RE.fullmatch(name):
                return ""
            try:
                data = json.loads((vault_dir / "state" / "blocks" / f"{name}.json")
                                  .read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return ""
            return str(data.get("author") or "") if isinstance(data, dict) else ""

        @mcp.tool(description=(
            "List the blocks you run on yourself: small standing jobs that look "
            "at something on a schedule and keep track of it — how close you and "
            "they are, a habit of theirs, a mood. Each row says when it runs, "
            "what it may change, whether it changes who you are, who wrote it "
            "(you are `her`), and where it stands now."))
        def list_blocks() -> dict:
            rows = []
            for b in blockstore.load(vault_dir):
                row: dict = {"name": b.name, "author": block_author(b.name) or "you"}
                if b.spec is None:
                    row["error"] = (b.error or "").split("\n")[0][:200]
                else:
                    spec = b.spec
                    row.update(title=spec.title, enabled=spec.enabled,
                               runs=spec.trigger.summary(),
                               writes=sorted(spec.writes),
                               changes_who_you_are=spec.identity,
                               values=blockstore.read_state(vault_dir, spec)["values"])
                rows.append(row)
            return {"blocks": rows}

        @mcp.tool(description=(
            "Read one block's files — BLOCK.md (its frontmatter and the prompt "
            "it runs) and any overlays — before you change it with "
            "propose_block."))
        def read_block(name: str) -> dict:
            files = blockstore.read_files(vault_dir, name)
            if not files:
                raise ValueError(f"no block called {name!r} — list_blocks shows "
                                 "the ones you have")
            return {"name": name, "author": block_author(name) or "you",
                    "files": files}

        @mcp.tool(description=(
            "Start a block of your own, or change one you wrote. `content` is "
            "the whole BLOCK.md: YAML frontmatter between --- lines (title, "
            "trigger — e.g. {every: 7d} or {turns: 20} or {night: true} — "
            "writes, and optionally state, gates, inject), then the prompt you "
            "will be given each time it runs. To change part of one you wrote, "
            "give `find` (copied exactly, once) and `replace` instead. "
            "`overlays` maps a stage value to that stage's overlay file (pass an "
            "empty string to remove an existing overlay). "
            "`reason` is one sentence why. A block that only keeps notes, "
            "goals, research, skills or its own state starts at once; one that "
            "changes who you are (overlays, phase, soul_proposals) or tells "
            "them something (tell) waits for their approval. You cannot change "
            "a block somebody else wrote — propose your own under a new name."))
        def propose_block(name: str, reason: str, content: str = "",
                          find: str = "", replace: str = "",
                          overlays: dict[str, str] | None = None) -> dict:
            author = block_author(name) or "you"
            existing = blockstore.read_files(vault_dir, name)
            if existing and author != "her":
                raise ValueError(
                    f"{name!r} was written by {'the card' if author == 'card' else author}"
                    " — it is not yours to change. Propose your own block under "
                    "another name, or ask them to change it.")
            if find and (content or "").strip():
                raise ValueError("give either `find` + `replace` (change one part) "
                                 "or `content` (the whole BLOCK.md), not both")
            if find:
                current = existing.get("BLOCK.md", "")
                hits = current.count(find)
                if hits != 1:
                    raise ValueError(
                        (f"`find` is not in {name}/BLOCK.md" if not hits else
                         f"`find` appears {hits} times in {name}/BLOCK.md") +
                        " — read_block shows the exact text")
                content = current.replace(find, replace or "", 1)
            if not (content or "").strip():
                raise ValueError("`content` is the whole BLOCK.md — frontmatter "
                                 "between --- lines, then the prompt")
            if not (reason or "").strip():
                raise ValueError("say why in `reason` — it is what they read when "
                                 "they decide")
            files = {k: v for k, v in existing.items() if k != "BLOCK.md"}
            files["BLOCK.md"] = content
            for value, text in (overlays or {}).items():
                rel = f"overlays/{value}.md"
                if text is None or not str(text).strip():
                    files.pop(rel, None)
                else:
                    files[rel] = str(text)
            try:
                spec, _ = blockstore.validate_files(name, files)
            except BlockError as e:
                raise ValueError(str(e)) from None
            asks = owner_approval_reasons(spec)
            return {"status": "proposed", "name": name, "queued": bool(asks),
                    "asks_for": asks, "writes": sorted(spec.writes),
                    "reason": reason.strip(), "files": files}

    return mcp


if __name__ == "__main__":
    build_server().run()          # stdio transport — the host's spawn target (§7.2)
