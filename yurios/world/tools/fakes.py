"""A deterministic ToolRunner (SPEC §27) — the tool loop's offline stand-in.

Same role as the voice fakes (B2 §3): the loop's behaviour — parsing, guarding,
continuation, cancellation — is what the tests pin; no server, no subprocess.
The real server's *contract* is pinned separately over an in-memory MCP session
(tests/test_mcp_contract.py).
"""
from __future__ import annotations

import json

from .client import ToolSpec

SPECS = [
    ToolSpec("set_timer", "Set a countdown timer.",
             {"properties": {"minutes": {"type": "number"},
                              "label": {"type": "string"},
                              "goal_id": {"type": "string"},
                              "completes_goal": {"type": "boolean"}},
              "required": ["minutes"]}),
    ToolSpec("cancel_timer", "Cancel a countdown timer that is still running.",
             {"properties": {"timer": {"type": "string"}}, "required": []}),
    ToolSpec("create_goal", "Create a real standing goal in the authoritative "
             "goal list when the user explicitly asks to set or add one.",
             {"properties": {"text": {"type": "string"},
                              "kind": {"type": "string",
                                       "enum": ["task", "reach_out"]}},
              "required": ["text"]}),
    ToolSpec("show_held_picture", "Show the user a picture you already made "
             "that they haven't seen — by the goal holding it, or by its "
             "picture_id from PICTURES YOU HAVEN'T SENT.",
             {"properties": {"goal_id": {"type": "string"},
                             "picture_id": {"type": "string"}},
              "required": []}),
    # Her desk and her skills (§34.2). Advertised here because they are the hands
    # the loop reaches for most, and a fake tool set that omitted them let the
    # loop's tests pass over the exact shape — a whole document as a JSON string
    # argument — that broke in the wild (see tooltags' docstring).
    ToolSpec("list_notes", "List what's on your desk — the notes and drafts "
             "you've written for yourself. `folder` narrows it to one subfolder.",
             {"properties": {"folder": {"type": "string"}}, "required": []}),
    ToolSpec("read_note", "Read one of your own notes back. For a guessed path, "
             "first use `list_notes` with its folder to find what exists. A "
             "known path can be read directly. `start_line` and "
             "`end_line` select an inclusive 1-based range.",
             {"properties": {"path": {"type": "string"},
                             "start_line": {"type": "integer"},
                             "end_line": {"type": "integer"}}, "required": ["path"]}),
    ToolSpec("count_note_lines", "Count the lines in one note.",
             {"properties": {"path": {"type": "string"}}, "required": ["path"]}),
    ToolSpec("write_note", "Write something down for yourself and keep it. "
             "`text` REPLACES the whole file.",
             {"properties": {"path": {"type": "string"},
                             "text": {"type": "string"}},
              "required": ["path", "text"]}),
    ToolSpec("append_note", "Add to the end of one of your notes without "
              "rewriting it.",
              {"properties": {"path": {"type": "string"},
                              "text": {"type": "string"}},
               "required": ["path", "text"]}),
    ToolSpec("edit_note", "Change one exact passage or inclusive line range in "
             "an existing note. `old_text` or `start_line` and `end_line` identify it.",
             {"properties": {"path": {"type": "string"},
                              "old_text": {"type": "string"},
                              "new_text": {"type": "string"},
                              "start_line": {"type": "integer"},
                              "end_line": {"type": "integer"}},
                "required": ["path", "new_text"]}),
    ToolSpec("delete_note", "Throw away one of your notes, for good.",
             {"properties": {"path": {"type": "string"}}, "required": ["path"]}),
    ToolSpec("read_skill", "Open one of your skills and get the instructions.",
             {"properties": {"name": {"type": "string"}}, "required": ["name"]}),
    ToolSpec("write_skill", "Write down how to do something, so you still know "
             "it next month.",
             {"properties": {"name": {"type": "string"},
                             "description": {"type": "string"},
                             "instructions": {"type": "string"}},
              "required": ["name", "description", "instructions"]}),
    ToolSpec("delete_skill", "Forget how to do something on purpose.",
             {"properties": {"name": {"type": "string"}}, "required": ["name"]}),
    ToolSpec("take_selfie", "Take a photo of yourself to share in the chat. "
             "`look` describes the picture in your own words; the rest are "
             "optional shorthands.",
             {"properties": {"look": {"type": "string"},
                             "rating": {"type": "string"},
                             "style": {"type": "string"},
                             "style_request": {"type": "string"},
                             "mode": {"type": "string", "enum": ["auto", "minimal"]},
                             "scene": {"type": "string"},
                             "mood": {"type": "string"},
                             "wardrobe": {"type": "string"},
                             "framing": {"type": "string"},
                              "lighting": {"type": "string"},
                              "avoid": {"type": "string"},
                              "goal_id": {"type": "string"},
                              "completes_goal": {"type": "boolean"}},
              "required": []}),
    ToolSpec("show_picture", "Share a picture of something that isn't you — "
             "what you're looking at, a place, a thing you're describing.",
             {"properties": {"subject": {"type": "string"},
                             "avoid": {"type": "string"}},
              "required": ["subject"]}),
    ToolSpec("web_search", "Search the web and get back a handful of titles, "
             "links and snippets.",
             {"properties": {"query": {"type": "string"},
                             "k": {"type": "integer"}},
              "required": ["query"]}),
    ToolSpec("read_page", "Read one web page and get back what it actually says.",
             {"properties": {"url": {"type": "string"}}, "required": ["url"]}),
    ToolSpec("research", "Go and find out about something properly — several "
             "searches' worth of reading, shelved so you keep it.",
             {"properties": {"topic": {"type": "string"},
                             "depth": {"type": "integer"}},
              "required": ["topic"]}),
    ToolSpec("propose_edit", "Propose a change to one of your own soul files. "
             "Read it with read_note first, then give `find` + `replace` for "
             "a patch or `content` for the complete new text; nothing takes "
             "effect until it is approved.",
             {"properties": {"surface": {"type": "string"},
                             "content": {"type": "string"},
                             "find": {"type": "string"},
                             "replace": {"type": "string"},
                             "reason": {"type": "string"}},
              "required": ["surface", "reason"]}),
    ToolSpec("list_blocks", "List the blocks you run on yourself.", {"properties": {}}),
    ToolSpec("read_block", "Read one block's files.",
             {"properties": {"name": {"type": "string"}}, "required": ["name"]}),
    ToolSpec("propose_block", "Start a block of your own, or change one you "
             "wrote; one that changes who you are waits for approval.",
             {"properties": {"name": {"type": "string"},
                             "content": {"type": "string"},
                             "find": {"type": "string"},
                             "replace": {"type": "string"},
                             "overlays": {"type": "object"},
                             "reason": {"type": "string"}},
              "required": ["name", "reason"]}),
]

#: What the fake `read_page` returns as page text. Long enough that the guard's
#: 600-char truncation actually bites, which is the thing test_tool_loop pins:
#: the model sees a cut copy while the shelf gets all of it.
FAKE_PAGE = ("This is a page about the thing you asked about. " * 30).strip()

#: What a note reads back as. Deliberately prose with line breaks and a quote in
#: it — the shape that has to survive the round trip through a marker.
FAKE_NOTE = ('# What I know about you\n\nYou said "later" and meant it.\n'
             '- you take your tea strong\n')


class FakeToolRunner:
    """Scripted results + a call log the tests read."""

    def __init__(self, results: dict[str, object] | None = None,
                 errors: dict[str, str] | None = None):
        self.results = results or {}
        self.errors = errors or {}
        self.calls: list[tuple[str, dict]] = []
        self.started = False
        self.closed = False

    async def start(self) -> list[ToolSpec]:
        self.started = True
        return list(SPECS)

    async def call(self, tool: str, args: dict) -> str:
        self.calls.append((tool, dict(args)))
        if tool in self.errors:
            raise RuntimeError(self.errors[tool])
        if tool in self.results:
            r = self.results[tool]
            return r if isinstance(r, str) else json.dumps(r)
        if tool == "set_timer":
            return json.dumps({"id": f"fake{len(self.calls)}",
                               "label": args.get("label") or "your timer",
                               "seconds": round(float(args.get("minutes", 1)) * 60),
                               "due": 0, "goal_id": args.get("goal_id") or None,
                               "completes_goal": bool(args.get("completes_goal"))})
        if tool == "cancel_timer":
            return json.dumps({"status": "ready",
                               "timer": " ".join(str(args.get("timer") or "").split())})
        if tool == "create_goal":
            return json.dumps({"status": "ready",
                               "text": " ".join(str(args.get("text") or "").split()),
                               "kind": args.get("kind") or "task"})
        if tool == "show_held_picture":
            return json.dumps({"status": "ready",
                               "goal_id": str(args.get("goal_id") or "").strip(),
                               "picture_id": str(args.get("picture_id") or "").strip()})
        if (tool in ("write_note", "append_note", "edit_note", "delete_note",
                     "count_note_lines")
                and str(args.get("path") or "").strip().lstrip("/").lower()
                .startswith("soul/")):
            # the real desk refuses it (mind/workspace.py `RESERVED`)
            raise RuntimeError("soul/ is your soul, not a place on your desk")
        if tool == "list_notes":
            return json.dumps({"folder": args.get("folder") or "",
                               "notes": [{"path": "research/learning_you.md",
                                          "bytes": 1220}]})
        if tool == "read_note":
            return json.dumps({"path": args.get("path"), "text": FAKE_NOTE,
                                "start_line": 1, "end_line": 3, "line_count": 3,
                                "truncated": False})
        if tool == "count_note_lines":
            return json.dumps({"path": args.get("path"), "lines": 3})
        if tool in ("write_note", "append_note", "edit_note"):
            return json.dumps({"path": args.get("path"),
                                "bytes": len(args.get("new_text") or args.get("text") or ""),
                                ("wrote" if tool == "write_note" else
                                 "appended" if tool == "append_note" else
                                  "edited"): True})
        if tool == "delete_note":
            return json.dumps({"path": args.get("path"), "deleted": True,
                               "note": ""})
        if tool == "read_skill":
            return json.dumps({"name": args.get("name"),
                               "description": "a way of doing something",
                               "instructions": FAKE_NOTE})
        if tool == "write_skill":
            return json.dumps({"name": args.get("name"),
                               "description": args.get("description"),
                               "saved": True})
        if tool == "delete_skill":
            return json.dumps({"name": args.get("name"), "deleted": True})
        if tool == "propose_edit":
            surface = str(args.get("surface") or "").replace("\\", "/")
            name = surface.split("/")[-1]
            if name == "CONSTITUTION.md":
                raise RuntimeError("your constitution is read-only, even to you")
            content = args.get("content") or ""
            find = args.get("find") or ""
            if find:
                if content.strip():
                    raise RuntimeError("give either find + replace or content, not both")
                if FAKE_NOTE.count(find) != 1:
                    raise RuntimeError("find must appear exactly once — read_note shows the text")
                content = FAKE_NOTE.replace(find, args.get("replace") or "", 1)
            if not content.strip():
                raise RuntimeError("content must not be empty")
            out: dict = {"status": "proposed", "surface": f"soul/{name}",
                         "queued": True, "risk": "high",
                         "reason": args.get("reason") or "", "chars": len(content)}
            if find:
                out["patch"] = {"find": find, "replace": args.get("replace") or ""}
            out["content"] = content            # last, as the real server sends it
            return json.dumps(out)
        if tool == "list_blocks":
            return json.dumps({"blocks": []})
        if tool == "read_block":
            raise RuntimeError(f"no block called {args.get('name')!r}")
        if tool == "propose_block":
            # the real server's contract, against the runner's own validator
            from yurios.blocks.spec import owner_approval_reasons, validate_files
            name = str(args.get("name") or "")
            files = {"BLOCK.md": str(args.get("content") or "")}
            for value, text in dict(args.get("overlays") or {}).items():
                files[f"overlays/{value}.md"] = str(text)
            try:
                spec, _ = validate_files(name, files)
            except ValueError as e:
                raise RuntimeError(str(e)) from None
            if not str(args.get("reason") or "").strip():
                raise RuntimeError("say why in `reason`")
            asks = owner_approval_reasons(spec)
            return json.dumps({"status": "proposed", "name": name,
                               "queued": bool(asks), "asks_for": asks,
                               "writes": sorted(spec.writes),
                               "reason": args.get("reason"), "files": files})
        if tool == "take_selfie":
            return json.dumps({"id": f"fake{len(self.calls)}",
                               "look": args.get("look") or None,
                               "rating": (args.get("rating") or "").strip() or None,
                               "style": args.get("style") or None,
                               "mode": args.get("mode") or "auto",
                               "scene": args.get("scene") or None,
                               "mood": args.get("mood") or None,
                               "wardrobe": args.get("wardrobe") or None,
                               "framing": args.get("framing") or None,
                                "lighting": args.get("lighting") or None,
                                "avoid": args.get("avoid") or None,
                                "goal_id": args.get("goal_id") or None,
                                "completes_goal": bool(args.get("completes_goal")),
                               "kind": "selfie", "status": "started",
                               "note": "the photo will appear in the chat shortly"})
        if tool == "show_picture":
            return json.dumps({"id": f"fake{len(self.calls)}",
                               "subject": (args.get("subject") or "").strip(),
                               "avoid": args.get("avoid") or None,
                               "kind": "picture", "status": "started",
                               "note": "the picture will appear in the chat shortly"})
        if tool == "web_search":
            return json.dumps({"query": args.get("query", ""), "results": [
                {"title": "an overview", "url": "https://example.invalid/overview",
                 "snippet": "A general introduction."},
                {"title": "the current state", "url": "https://example.invalid/current",
                 "snippet": "Where it stands now."}]})
        if tool == "read_page":
            url = args.get("url") or "https://example.invalid/overview"
            return json.dumps({"url": url, "title": f"page: {url}",
                               "gist": FAKE_PAGE[:400], "chars": len(FAKE_PAGE),
                               "text": FAKE_PAGE, "status": "read"})
        if tool == "research":
            return json.dumps({"id": f"fake{len(self.calls)}",
                               "topic": (args.get("topic") or "").strip(),
                               "depth": int(args.get("depth") or 3),
                               "kind": "research", "status": "started",
                               "note": "what you find will appear in the chat shortly"})
        raise RuntimeError(f"unknown tool: {tool}")

    async def close(self) -> None:
        self.closed = True
