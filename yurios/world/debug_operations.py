"""Attributing successful desk operations to individual Context windows (SPEC §24.4)."""
from __future__ import annotations

import re
from collections.abc import Iterable, Iterator

from yurios.mind.hands import HANDS, TELL, parse_intent

from .tooltags import ToolTagParser, without_reasoning

READS = {"read_note"}
WRITES = {"write_note", "append_note", "edit_note"}
DIRECT_SCOPES = {"reads": READS, "writes": WRITES}


def _requests(kind: str, completion: str) -> Iterator[tuple[str, dict]]:
    if kind == "chat_turn":
        # Chat can make several calls. The corpus interleaves their markers
        # with the answers the host inserted after each pass.
        parser = ToolTagParser()
        reply = re.sub(r"\n\[\[\w+ → .*?\]\]\n", "\n", without_reasoning(completion), flags=re.S)
        _, calls = parser.push(reply)
        for call in calls:
            yield call.tool, call.args
    else:
        # A step can name several hands but runs only its first parsed call.
        intent = parse_intent(completion, allowed=(*HANDS, TELL))
        if intent.kind == "use" and not intent.fumbled:
            yield intent.tool, intent.args


class FileOperations:
    """Keep audit arguments private. Look up a recorded source by ID even
    when the turn was committed outside its original correlation scope."""

    def __init__(self, calls: Iterable[dict], pattern: re.Pattern):
        self.by_corr: dict[str, list[dict]] = {}
        self.by_prompt: dict[str, list[dict]] = {}
        self.legacy: dict[str, list[dict]] = {}
        for call in calls:
            args = call.get("args")
            path = args.get("path") if isinstance(args, dict) else None
            if call.get("verdict") != "ok" or not isinstance(path, str) or not pattern.search(path):
                continue
            corr, pid = call.get("corr_id"), call.get("source_prompt_id")
            if pid:
                self.by_prompt.setdefault(pid, []).append(call)
            if corr:
                self.by_corr.setdefault(corr, []).append(call)
                if "source_prompt_id" not in call and call.get("tool") in READS | WRITES:
                    self.legacy.setdefault(corr, []).append(call)

    def observe(self, row: dict, completion: str) -> None:
        """Check uniqueness across all retained replies, before day/kind filters."""
        calls = self.legacy.get(row.get("corr_id") or "")
        if not calls or not completion or not row.get("id"):
            return
        for tool, args in _requests(row.get("kind") or "", completion):
            for call in calls:
                if tool == call["tool"] and args == call["args"]:
                    call.setdefault("_candidates", set()).add(row["id"])

    def summaries(self, row: dict, scope: str) -> list[dict]:
        pid = row.get("id")
        direct = DIRECT_SCOPES.get(scope)
        out = []
        for call in self.by_prompt.get(pid or "", []):
            if not direct or call["tool"] in direct:
                out.append({"tool": call["tool"], "path": call["args"]["path"],
                            "attribution": "recorded"})
        for call in self.by_corr.get(row.get("corr_id") or "", []):
            if pid and call.get("source_prompt_id") == pid:
                continue
            inferred = bool(pid and call.get("_candidates") == {pid})
            if direct and (not inferred or call["tool"] not in direct):
                continue
            out.append({"tool": call.get("tool"), "path": call["args"]["path"],
                        "attribution": "inferred" if inferred else "related"})
        return out
