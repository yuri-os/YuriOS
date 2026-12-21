"""The live voice report measures what reaches the room and each provider pass."""
from __future__ import annotations

import json
from types import SimpleNamespace

from scripts import live_check
from yurios.app.providers.gguf import GGUFChatModel
from yurios.kernel.hub import EventHub


async def test_voice_report_separates_drafts_generation_and_filing(tmp_path, monkeypatch):
    now = 0.0
    monkeypatch.setattr(live_check, "time", SimpleNamespace(perf_counter=lambda: now))
    monkeypatch.setattr(live_check, "VOICE_LINES", ("one", "two"))
    hub = EventHub()

    class Chat(GGUFChatModel):
        async def stream(self, messages, *, prompt_stats):
            nonlocal now
            now += 1
            yield "<think>hidden</think>"
            now += 1
            prompt_stats.evaluated_tokens = 30
            prompt_stats.restored_tokens = 480
            prompt_stats.restore_seconds = 0.05
            prompt_stats.kept_bytes = 155_000_000
            yield "Visible."

    chat = Chat("gguf/test", SimpleNamespace(chat_thinking=False), temperature=0)
    sessions = []

    async def run(line, *, channel, session_id):
        nonlocal now
        sessions.append(session_id)
        for i in range(2 if line == "one" else 1):
            if i:
                now += 8  # a tool between passes
            messages = [dict(role="system", content="card"), dict(role="user", content=line)]
            async for token in chat.stream(messages):
                if token == "Visible.":
                    hub.publish("draft", {"text": token})
        now += 5  # post-turn filing
        return {"session_id": "session", "message": {"text": "Visible."}}

    rt = SimpleNamespace(
        cfg=SimpleNamespace(chat_model=chat.model), hub=hub, turns=SimpleNamespace(run=run),
        brain=SimpleNamespace(state=SimpleNamespace(chat=chat)),
        mind=SimpleNamespace(bus=SimpleNamespace(next=lambda _: ([], 0))))
    await live_check.scenario_voice(SimpleNamespace(rt=rt, root=tmp_path / "run"))
    assert sessions == [None, "session"]
    assert "publish" not in vars(hub) and "stream" not in vars(chat)
    report = json.loads((tmp_path / "voice-run.json").read_text())
    first, second = report["turns"]
    assert first["first_visible_seconds"] == second["first_visible_seconds"] == 2
    assert first["generation_seconds"] == 4 and first["seconds"] == 17
    assert first["evaluated_tokens"] == 60 and first["restored_tokens"] == 960
    assert first["restored"] == 2 and first["restore_seconds"] == 0.1
    assert first["kept_mb"] == 155
    assert second["generation_seconds"] == 2 and second["seconds"] == 7
    assert report["median_seconds"] == 12 and report["median_generation_seconds"] == 3
