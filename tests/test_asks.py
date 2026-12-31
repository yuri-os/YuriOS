"""What is waiting on you, in the chat as well as the panel (SPEC §41.7, §23.2).

`world/asks.py` keeps a `role: "ask"` row in her chat for every block stage
parked for your OK and every edit to who she is that she queued: posted once,
answered wherever you answer it, folded into the log so a reload draws the
answer instead of the buttons — and never a line either of you said.
"""
from __future__ import annotations

import pytest

pytest.importorskip("fastapi")

from yurios import blocks                                     # noqa: E402
from yurios.app.conversation import ConversationLog, swipeable  # noqa: E402
from yurios.world.asks import Asks                            # noqa: E402

from . import test_blocks_routes as _blocks_routes            # noqa: E402
from . import test_mind_routes as _mind_routes                # noqa: E402

#: Shared by name, the way test_blocks_routes shares the house's `board`: the
#: slow-burn runtime with a real mind, and a served app with a real tick.
runtime = _blocks_routes.runtime
client_with_mind = _mind_routes.client_with_mind
STAGED, WARM = _blocks_routes.STAGED, _blocks_routes.WARM


def capture(hub) -> list[dict]:
    said: list[dict] = []
    real = hub.publish
    hub.publish = lambda type_, payload, **kw: (
        said.append({"type": type_, **payload}), real(type_, payload, **kw))[1]
    return said


def park(vault, to: str = "devoted", ref: str = "bp-1") -> None:
    """Park a stage the way a run does (blocks/state.py `record`)."""
    b = blocks.get(vault, "slow-burn")
    state = blocks.read_state(vault, b.spec)
    state["pending"] = {"id": ref, "var": "stage", "from": "close", "to": to,
                        "evidence": ["you remembered", "you kept it",
                                     "the lighthouse", "a fourth"]}
    blocks.write_state(vault, "slow-burn", state)


def asked(c) -> list[dict]:
    return [m for m in c.get("/api/history").json()["messages"] if m["role"] == "ask"]


# ------------------------------------------------------------- the log


def test_an_answer_folds_into_its_row_and_outlives_compaction(tmp_path):
    log = ConversationLog(tmp_path)
    log.add({"id": "a1", "role": "ask", "text": "x",
             "ask": {"kind": "block", "ref": "bp-1"}})
    log.settle("a1", {"outcome": "yes", "to": "devoted"})
    [row] = ConversationLog(tmp_path).entries()
    assert row["answer"] == {"outcome": "yes", "to": "devoted"}
    with log._lock:
        log._compact()
    raw = (tmp_path / "state" / "conversation.jsonl").read_text()
    assert "settle_for" not in raw                     # folded into its row
    [row] = ConversationLog(tmp_path).entries()
    assert row["answer"]["outcome"] == "yes"


def test_an_ask_is_never_something_either_of_you_said(tmp_path):
    """§39.1: a question drawn under her reply does not make it the past —
    the reply is still the last word, and can still be asked again."""
    rows = [{"id": "u", "role": "user", "text": "hi", "session_id": "s", "w": 1, "d": 1},
            {"id": "h", "role": "assistant", "text": "hey", "session_id": "s",
             "turn_id": "t", "channel": "web", "w": 1, "d": 1},
            {"id": "a", "role": "ask", "text": "she asks", "d": 1}]
    assert swipeable(rows) == {"h"}
    log = ConversationLog(tmp_path)
    for row in rows:
        log._append(row)
    assert [r["id"] for r in log.said(10)] == ["u", "h"]
    assert all(r["role"] != "ask" for r in log.window("s", 10))


# ------------------------------------------------------------- a parked stage


def test_a_parked_stage_is_asked_in_the_chat_and_your_yes_answers_it(runtime):
    c, rig = runtime
    rt = c.app.state.rt
    c.put("/api/mind/blocks/slow-burn/state", json={"values": {"stage": "close"}})
    said = capture(rt.hub)
    park(rig.vault)
    rt.asks.sync()
    [row] = asked(c)
    ask = row["ask"]
    assert (ask["kind"], ask["ref"], ask["block"]) == ("block", "bp-1", "slow-burn")
    assert (ask["from"], ask["to"]) == ("close", "devoted")
    assert ask["evidence"] == ["you remembered", "you kept it", "the lighthouse"]
    assert "devoted" in row["text"] and "answer" not in row
    assert [e["id"] for e in said if e["type"] == "message"] == [row["id"]]
    rt.asks.sync()                                     # a second look asks nothing twice
    assert len(asked(c)) == 1

    r = c.post("/api/mind/blocks/slow-burn/pending", json={"approve": True, "ref": "bp-1"})
    assert r.json()["state"]["values"]["stage"] == "devoted"
    [row] = asked(c)
    assert row["answer"]["outcome"] == "yes" and row["answer"]["to"] == "devoted"
    settled = [e for e in said if e["type"] == "ask_settled"]
    assert [(e["id"], e["answer"]["outcome"]) for e in settled] == [(row["id"], "yes")]
    # a reload — a fresh log over the same file — draws the answer, not buttons
    [kept] = [r for r in ConversationLog(rig.vault).entries() if r["role"] == "ask"]
    assert kept["answer"]["outcome"] == "yes"


def test_not_yet_is_said_as_not_yet(runtime):
    c, rig = runtime
    rt = c.app.state.rt
    c.put("/api/mind/blocks/slow-burn/state", json={"values": {"stage": "close"}})
    park(rig.vault)
    rt.asks.sync()
    c.post("/api/mind/blocks/slow-burn/pending", json={"approve": False, "ref": "bp-1"})
    [row] = asked(c)
    assert row["answer"]["outcome"] == "no"


def test_an_answer_to_a_question_since_replaced_is_refused(runtime):
    """The card you read is the question you answer (§41.7). A run parked
    another while it was up — another target, other quotes — and an answer
    that named only the block decided that one instead."""
    c, rig = runtime
    c.put("/api/mind/blocks/slow-burn/state", json={"values": {"stage": "close"}})
    park(rig.vault, to="friend", ref="bp-1")
    rt = c.app.state.rt
    rt.asks.sync()
    park(rig.vault, to="devoted", ref="bp-2")          # replaced while you read it
    r = c.post("/api/mind/blocks/slow-burn/pending", json={"approve": True, "ref": "bp-1"})
    assert r.status_code == 409 and r.json()["detail"] == (
        "that question was replaced — slow-burn now asks about devoted; answer that one")
    b = blocks.get(rig.vault, "slow-burn")
    st = blocks.read_state(rig.vault, b.spec)
    assert st["values"]["stage"] == "close" and st["pending"]["id"] == "bp-2"
    # an answer that names no question is not taken at all
    assert c.post("/api/mind/blocks/slow-burn/pending",
                  json={"approve": True}).status_code == 422
    r = c.post("/api/mind/blocks/slow-burn/pending", json={"approve": True, "ref": "bp-2"})
    assert r.status_code == 200 and r.json()["state"]["values"]["stage"] == "devoted"


def test_a_stage_you_set_by_hand_takes_the_question_back(runtime):
    c, rig = runtime
    rt = c.app.state.rt
    c.put("/api/mind/blocks/slow-burn/state", json={"values": {"stage": "close"}})
    park(rig.vault)
    rt.asks.sync()
    c.put("/api/mind/blocks/slow-burn/state", json={"values": {"stage": "friend"}})
    [row] = asked(c)
    assert row["answer"]["outcome"] == "gone"


def test_a_new_stage_parked_over_an_old_one_asks_again(runtime):
    c, rig = runtime
    rt = c.app.state.rt
    park(rig.vault, to="devoted", ref="bp-1")
    rt.asks.sync()
    park(rig.vault, to="close", ref="bp-2")
    rt.asks.sync()
    first, second = asked(c)
    assert first["answer"]["outcome"] == "gone"
    assert second["ask"]["ref"] == "bp-2" and "answer" not in second


def test_after_a_restart_she_does_not_ask_twice(runtime):
    c, rig = runtime
    rt = c.app.state.rt
    park(rig.vault)
    rt.asks.sync()
    # a new process: the same log on disk, an empty ring
    again = Asks(vault_dir=rig.vault, chatlog=ConversationLog(rig.vault),
                 transcript=[], hub=rt.hub, clock=rt.clock, ring_size=200)
    again.sync()
    assert len(asked(c)) == 1
    state = blocks.read_state(rig.vault, blocks.get(rig.vault, "slow-burn").spec)
    state.pop("pending", None)
    blocks.write_state(rig.vault, "slow-burn", state)
    again.sync()                                       # …and still remembers to settle it
    [row] = [r for r in ConversationLog(rig.vault).entries() if r["role"] == "ask"]
    assert row["answer"]["outcome"] == "gone"


def test_a_block_switched_off_takes_its_question_back(runtime):
    """The panel stops asking about a block that is off; so does the chat."""
    c, rig = runtime
    park(rig.vault)
    c.app.state.rt.asks.sync()
    files = blocks.read_files(rig.vault, "slow-burn")
    files["BLOCK.md"] = blocks.set_enabled(files["BLOCK.md"], False)
    c.put("/api/mind/blocks/files/slow-burn", json={"files": files})   # its commit syncs
    [row] = asked(c)
    assert row["answer"]["outcome"] == "gone"


def test_withdrawn_approval_cannot_change_disabled_block_or_user_md(runtime):
    """Submitting a previously parked approval after the block is switched off
    must fail (409), leave stage unchanged, and never rewrite USER.md."""
    c, rig = runtime
    user_md = rig.vault / "soul" / "USER.md"
    user_md.write_text(
        "---\nsoul: user\nruntime_only: true\n---\n\n"
        "## Current relationship phase\n\nclose — steady\n",
        encoding="utf-8",
    )
    park(rig.vault, ref="bp-1", to="devoted")
    spec = blocks.get(rig.vault, "slow-burn").spec
    st = blocks.read_state(rig.vault, spec)
    st["values"]["stage"] = "close"
    blocks.write_state(rig.vault, "slow-burn", st)
    c.app.state.rt.asks.sync()

    # Disable directly on disk (so state.pending is still present) to exercise
    # the decision guard as well as the chat withdrawal.
    block_path = rig.vault / "blocks" / "slow-burn" / "BLOCK.md"
    block_path.write_text(
        blocks.set_enabled(block_path.read_text(encoding="utf-8"), False),
        encoding="utf-8",
    )
    c.app.state.rt.asks.sync()
    [row] = asked(c)
    assert row["answer"]["outcome"] == "gone"

    res = c.post("/api/mind/blocks/slow-burn/pending",
                 json={"approve": True, "ref": "bp-1"})
    assert res.status_code == 409
    spec = blocks.get(rig.vault, "slow-burn").spec
    assert blocks.read_state(rig.vault, spec)["values"]["stage"] == "close"
    assert "devoted" not in user_md.read_text(encoding="utf-8")


# ------------------------------------------------------------- her edits


async def test_an_edit_she_queued_is_asked_and_her_tick_says_your_answer(client_with_mind):
    c, rig = client_with_mind
    rt = c.app.state.rt
    rig.mind.asks = rt.asks                            # as Runtime._build_mind wires it
    persona = ("---\nsoul: persona\nmutable: true\npersonality: \"quiet\"\n"
               "---\n# Persona\n\n## Appearance\n\nv2\n\n## Manner\n\nv2\n"
               "\n## Inner life\n\nHer music.\n\n## Growth\n\nKeep practising.\n")
    edit = rig.mind.selfedit.propose("soul/PERSONA.md", persona, reason="grown")
    mine = rig.mind.selfedit.propose_block(
        "how-we-talk", {"BLOCK.md": STAGED, "overlays/warm.md": WARM},
        reason="to change how I talk as we get closer")
    await rig.mind.tick()                              # the tick's end brings the chat up to date
    rows = {r["ask"]["ref"]: r for r in asked(c)}
    assert set(rows) == {edit.id, mine.id}
    persona_ask, block_ask = rows[edit.id]["ask"], rows[mine.id]["ask"]
    assert persona_ask["kind"] == "edit" and persona_ask["surface"] == "soul/PERSONA.md"
    assert persona_ask["reason"] == "grown" and "+v2" in persona_ask["diff"]
    assert block_ask["block"] == "how-we-talk" and block_ask["asks_for"] == ["overlays"]
    assert "how-we-talk" in rows[mine.id]["text"]

    assert c.post(f"/api/mind/edits/{edit.id}", json={"approve": True}).status_code == 200
    assert c.post(f"/api/mind/edits/{mine.id}", json={"approve": False}).status_code == 200
    assert all("answer" not in r for r in asked(c))    # the route queues; her tick rules
    await rig.mind.tick()
    rows = {r["ask"]["ref"]: r for r in asked(c)}
    assert rows[edit.id]["answer"]["outcome"] == "yes"
    assert rows[edit.id]["answer"]["revised"] is False
    assert rows[mine.id]["answer"]["outcome"] == "no"


async def test_an_edit_she_takes_back_is_no_longer_asked(client_with_mind):
    c, rig = client_with_mind
    rt = c.app.state.rt
    rig.mind.asks = rt.asks
    persona = ("---\nsoul: persona\nmutable: true\npersonality: \"quiet\"\n"
               "---\n# Persona\n\n## Appearance\n\nv3\n\n## Manner\n\nv3\n"
               "\n## Inner life\n\nHer music.\n\n## Growth\n\nKeep practising.\n")
    edit = rig.mind.selfedit.propose("soul/PERSONA.md", persona, reason="grown")
    rt.asks.sync()
    rig.mind.selfedit.withdraw(edit.id)
    await rig.mind.tick()
    [row] = asked(c)
    assert row["answer"]["outcome"] == "gone"


def test_with_her_mind_off_no_edit_is_asked(runtime):
    c, rig = runtime
    rt = c.app.state.rt
    assert rig.mind.selfedit.propose_block(
        "how-we-talk", {"BLOCK.md": STAGED, "overlays/warm.md": WARM},
        reason="r").outcome == "queued"
    rt.mind = None
    rt.asks.sync()
    assert asked(c) == []


def test_blocks_off_suppresses_block_asks(runtime):
    c, rig = runtime
    rt = c.app.state.rt
    park(rig.vault)
    rt.cfg = rt.cfg.model_copy(update={"blocks_enabled": False})
    rt.asks.sync()
    assert asked(c) == []
