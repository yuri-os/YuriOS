"""Blocks on the wire (SPEC §41.6–§41.8): the runtime's /api/mind/blocks, the
house's /api/characters/<id>/blocks, her hands, and the card.

The host half runs with both characters parked — the settings tab must work
with her stopped — and the runtime half with a real mind and a scripted
model, the way test_mind_routes builds one.
"""
from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
from starlette.testclient import TestClient            # noqa: E402

from yurios import blocks                                     # noqa: E402
from yurios.characters.creator import create_from_preset      # noqa: E402
from yurios.characters import CharacterRegistry               # noqa: E402
from yurios.desktop.voice.backends.fakes import FakeBrain     # noqa: E402
from yurios.mind.selfedit import SelfEdit                     # noqa: E402
from yurios.world import blockfiles                           # noqa: E402
from yurios.world.main import create_app                      # noqa: E402

from .conftest import make_mind                               # noqa: E402
from .test_blocks_mind import DAY, SlowBurnModel, slow_burn, talk  # noqa: E402
from . import test_house_settings as _house                   # noqa: E402

#: The house fixture from test_house_settings, shared by name (pytest finds a
#: fixture by the module attribute, so an assignment is enough).
board = _house.board

NOTES_BLOCK = """---
title: Running
trigger: {every: 7d}
writes: [notes]
---
Read what they said about their running this week and keep one note on how it goes.
"""

STAGED = """---
title: How we talk
trigger: {turns: 20}
writes: [state, overlays]
state:
  mood: {type: choice, values: [plain, warm], start: plain}
overlays: {by: mood}
---
Decide whether {{char}} has become warm with {{user}}, from what they said.
"""

WARM = "## Manner\n\nShe is warm with them now.\n"


# ------------------------------------------------------------- the house


def preset(board) -> str:
    made = board.client.post("/api/blocks/library/slow-burn/character",
                             json={"start": False})
    assert made.status_code == 201, made.text
    return made.json()["character"]["id"]


def test_the_library_lists_the_presets(board):
    rows = board.client.get("/api/blocks/library").json()["blocks"]
    assert "slow-burn" in [r["name"] for r in rows]
    assert all("error" not in r for r in rows)


def test_a_block_from_the_library_is_the_houses_and_works_with_her_stopped(board):
    r = board.client.post("/api/characters/yuri/blocks/install",
                          json={"library": "slow-burn"})
    assert r.status_code == 200, r.text
    listing = board.client.get("/api/characters/yuri/blocks").json()
    assert listing["running"] is False
    [row] = listing["blocks"]
    assert row["author"] == "house" and row["identity"]
    assert row["state"]["values"]["stage"] == "stranger"
    assert row["gates"]["acquaintance"]["parts"][0]["text"] == "stats.turns >= 25"
    assert board.client.post("/api/characters/yuri/blocks/install",
                             json={"library": "slow-burn"}).status_code == 409


def test_an_unknown_preset_is_a_404_not_a_crash(board):
    r = board.client.post("/api/characters/yuri/blocks/install",
                          json={"library": "no-such-preset"})
    assert r.status_code == 404


def test_a_block_is_validated_whole_and_refused_with_a_sentence(board):
    bad = board.client.put("/api/characters/yuri/blocks/running",
                           json={"files": {"BLOCK.md": NOTES_BLOCK.replace(
                               "{every: 7d}", "{every: 1m}")}})
    assert bad.status_code == 422 and "at least 10m" in bad.json()["detail"]
    sneaky = board.client.put("/api/characters/yuri/blocks/running", json={
        "files": {"BLOCK.md": NOTES_BLOCK, "../../soul/PERSONA.md": "x"}})
    assert sneaky.status_code == 422
    vault = Path(board.registry.require("yuri").paths.vault)
    assert not (vault / "soul" / "PERSONA.md").exists()
    ok = board.client.put("/api/characters/yuri/blocks/running",
                          json={"files": {"BLOCK.md": NOTES_BLOCK}})
    assert ok.status_code == 200 and ok.json()["created"]
    row = board.client.get("/api/characters/yuri/blocks/running").json()["row"]
    assert row["author"] == "you" and not row["identity"]


def test_switches_and_owner_switches(board):
    board.client.put("/api/characters/yuri/blocks/how-we-talk",
                     json={"files": {"BLOCK.md": STAGED, "overlays/warm.md": WARM}})
    off = board.client.post("/api/characters/yuri/blocks/how-we-talk/enabled",
                            json={"enabled": False})
    assert off.status_code == 200
    vault = Path(board.registry.require("yuri").paths.vault)
    assert "enabled: false" in (vault / "blocks" / "how-we-talk" / "BLOCK.md").read_text()
    owner = board.client.put("/api/characters/yuri/blocks/how-we-talk/owner",
                             json={"panel": True, "auto_apply": "yes", "author": "her"})
    assert owner.json()["owner"] == {"auto_apply": True, "panel": True}
    state = json.loads((vault / "state" / "blocks" / "how-we-talk.json").read_text())
    assert state["author"] == "you"           # a switch is not a provenance edit
    # and the overlay file is still there after a toggle
    assert (vault / "blocks" / "how-we-talk" / "overlays" / "warm.md").is_file()


def test_a_style_is_chosen_from_the_house_and_given_back(board):
    """The Blocks page's picker, with her stopped (§11.4.5)."""
    url = "/api/characters/yuri/blocks/affection-style"
    board.client.post("/api/characters/yuri/blocks/install",
                      json={"library": "affection-style"})

    def at():
        row = board.client.get(url).json()["row"]
        return row["state"]["values"]["style"], bool(row["owner"].get("hold"))
    assert at() == ("as-written", False)                     # auto is where it starts
    assert board.client.put(f"{url}/state",
                            json={"values": {"style": "open"}}).status_code == 200
    assert at() == ("open", True)
    assert board.client.put(f"{url}/state", json={"hold": False}).status_code == 200
    assert at() == ("open", False)
    for bad in ({"values": {"style": "smug"}}, {"values": ["open"]}, {"hold": "no"}):
        assert board.client.put(f"{url}/state", json=bad).status_code == 422
    assert at() == ("open", False)
    # the owner switches cannot reach it, and an arc has nothing to hold
    board.client.put(f"{url}/owner", json={"hold": True})
    assert at() == ("open", False)
    board.client.post("/api/characters/yuri/blocks/install", json={"library": "slow-burn"})
    assert board.client.put("/api/characters/yuri/blocks/slow-burn/state",
                            json={"hold": True}).status_code == 422


def test_export_carries_the_design_and_never_the_state(board):
    board.client.post("/api/characters/yuri/blocks/install", json={"library": "slow-burn"})
    vault = Path(board.registry.require("yuri").paths.vault)
    state = vault / "state" / "blocks" / "slow-burn.json"
    data = json.loads(state.read_text())
    data["history"] = [{"evidence": ["a secret thing they said once"]}]
    state.write_text(json.dumps(data))
    archive = board.client.get("/api/characters/yuri/blocks/export")
    names = zipfile.ZipFile(io.BytesIO(archive.content)).namelist()
    assert "slow-burn/BLOCK.md" in names and "slow-burn/overlays/devoted.md" in names
    assert not [n for n in names if "state" in n or "notes" in n]
    assert b"a secret thing" not in archive.content
    # …and into another character, who starts at the beginning
    r = board.client.post("/api/characters/mia/blocks/import",
                          files={"files": ("blocks.zip", archive.content)})
    assert r.json()["imported"] == ["slow-burn"]
    again = board.client.post("/api/characters/mia/blocks/import",
                              files={"files": ("blocks.zip", archive.content)})
    assert again.json()["skipped"] == ["slow-burn"]
    mia = Path(board.registry.require("mia").paths.vault)
    fresh = json.loads((mia / "state" / "blocks" / "slow-burn.json").read_text())
    assert fresh["values"]["stage"] == "stranger" and fresh["history"] == []
    assert fresh["author"] == "you"


def test_an_import_bounds_what_it_reads_not_what_the_zip_claims(board, monkeypatch):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as z:
        z.writestr("big/BLOCK.md", "short")
    monkeypatch.setattr(zipfile.ZipFile, "open", lambda *_a, **_k: io.BytesIO(
        b"x" * (blockfiles.MAX_IMPORT_TOTAL_BYTES + 1)))
    r = board.client.post("/api/characters/yuri/blocks/import",
                          files={"files": ("b.zip", buffer.getvalue())})
    assert r.json()["refused"] and not r.json()["imported"]


def test_copy_to_another_character(board):
    board.client.put("/api/characters/yuri/blocks/running",
                     json={"files": {"BLOCK.md": NOTES_BLOCK}})
    r = board.client.post("/api/characters/yuri/blocks/running/copy", json={"to": "mia"})
    assert r.status_code == 200
    assert board.client.get("/api/characters/mia/blocks/running").status_code == 200
    assert board.client.post("/api/characters/yuri/blocks/running/copy",
                             json={"to": "mia"}).status_code == 409


def test_a_preset_character_is_stage_neutral_and_starts_at_stranger(board):
    cid = preset(board)
    record = board.registry.require(cid)
    vault = Path(record.paths.vault)
    assert record.lifecycle.enabled and not record.lifecycle.review_required
    soul = vault / "soul"
    assert "Nobody routes here" in (soul / "BOOTSTRAP.md").read_text()
    user_md = (soul / "USER.md").read_text()
    assert "stranger — she does not know them yet" in user_md
    row = board.client.get(f"/api/characters/{cid}/blocks").json()["blocks"][0]
    assert row["author"] == "house" and row["enabled"]
    # the preview: her whole first turn, tagged, at any stage
    p = board.client.get(f"/api/characters/{cid}/blocks/slow-burn/preview",
                         params={"value": "acquaintance", "probe": "what are you"}).json()
    assert p["clean"] and p["value"] == "acquaintance"
    tags = {x["tag"] for x in p["passages"]}
    assert tags == {"same", "staged"}
    voice = next(x for x in p["passages"] if x["text"].startswith("## VOICE LAW"))
    assert voice["tag"] == "same"
    audit = board.client.get(f"/api/characters/{cid}/blocks/slow-burn/audit").json()
    assert audit["clean"]


def test_a_preset_cards_export_carries_the_block_and_reimports_parked(board, tmp_path):
    from yurios.characters.exporter import ExportOptions, build_export
    from yurios.characters.importer import CharacterImporter
    cid = preset(board)
    record = board.registry.require(cid)
    result = build_export(record, ExportOptions(), user_name="Sam")
    registry = CharacterRegistry(tmp_path / "elsewhere")
    landed = CharacterImporter(registry, initialize_git=False).import_card(result.png)
    vault = Path(landed.paths.vault)
    [b] = blocks.load(vault)
    assert b.name == "slow-burn" and b.spec is not None
    # the arc is what the card is for: it lands on, and she lands parked —
    # approving her is the yes, and unticking it at review the no (§41.8)
    assert b.spec.enabled
    assert landed.lifecycle.review_required and not landed.lifecycle.enabled
    state = blocks.read_state(vault, b.spec)
    assert state["author"] == "card" and state["values"]["stage"] == "stranger"
    assert set(b.overlays) == {"acquaintance", "friend", "close", "devoted"}
    # …and owns her phase line from the start, as one switched on later would
    user_md = (vault / "soul" / "USER.md").read_text(encoding="utf-8")
    assert blocks.phase_line(vault).startswith("stranger — ")
    assert blocks.phase_line(vault) in user_md


def test_a_block_the_card_ships_switched_off_imports_switched_off(board, tmp_path):
    from yurios.characters.exporter import ExportOptions, build_export
    from yurios.characters.importer import CharacterImporter
    cid = preset(board)
    record = board.registry.require(cid)
    path = Path(record.paths.vault) / "blocks" / "slow-burn" / "BLOCK.md"
    path.write_text(blocks.set_enabled(path.read_text(encoding="utf-8"), False),
                    encoding="utf-8")
    result = build_export(record, ExportOptions(), user_name="Sam")
    registry = CharacterRegistry(tmp_path / "elsewhere")
    landed = CharacterImporter(registry, initialize_git=False).import_card(result.png)
    vault = Path(landed.paths.vault)
    [b] = blocks.load(vault)
    assert b.spec is not None and not b.spec.enabled
    assert blocks.phase_line(vault) == ""


def test_an_export_refuses_a_card_that_would_carry_their_words(board):
    from yurios.characters.exporter import ExportOptions, build_export
    from yurios.characters.privacy import CardExportError
    cid = preset(board)
    record = board.registry.require(cid)
    vault = Path(record.paths.vault)
    secret = "my sister moved to lisbon last spring and I miss her"
    state = vault / "state" / "blocks" / "slow-burn.json"
    data = json.loads(state.read_text())
    data["history"] = [{"var": "stage", "evidence": [secret]}]
    state.write_text(json.dumps(data))
    overlay = vault / "blocks" / "slow-burn" / "overlays" / "friend.md"
    overlay.write_text(overlay.read_text() + f"\n## Inner life\n\nShe knows {secret}.\n")
    with pytest.raises(CardExportError):
        build_export(record, ExportOptions(), user_name="Sam")


# ------------------------------------------------------------- the runtime


@pytest.fixture
def runtime(cfg, seeded_vault):
    vault = slow_burn(seeded_vault)
    app_cfg = cfg.model_copy(update={"tools_backend": "off", "mind_enabled": False})
    app = create_app(app_cfg, brain=FakeBrain())
    rig = make_mind(cfg, vault, utility=SlowBurnModel())
    with TestClient(app) as c:
        rt = c.app.state.rt
        rt.mind = rig.mind
        rt.signals = rig.mind.bus
        rig.vault = vault
        yield c, rig


def test_the_roster_explains_every_gate(runtime):
    c, rig = runtime
    body = c.get("/api/mind/blocks").json()
    assert body["running"] and body["enabled"]
    [row] = body["blocks"]
    # installed at t=0 by the rig, so the 12h interval is long past — and with
    # nothing said since, the roster says exactly that rather than "not yet"
    assert row["due"] is False and row["why"] == (
        "its interval has passed, but nothing new has been said")
    assert row["next"].startswith("in 12 turns")
    assert row["gates"]["friend"]["holds"] is False


def test_a_dry_run_shows_everything_and_writes_nothing(runtime):
    c, rig = runtime
    talk(rig.vault, rig.clock, DAY * 7)
    before = (rig.vault / "state" / "blocks" / "slow-burn.json").read_text()
    out = c.post("/api/mind/blocks/slow-burn/run", json={"dry_run": True}).json()
    assert out["dry_run"] and out["after"]["stage"] == "acquaintance"
    assert out["system"] and out["user"] and out["completion"]
    assert {v["step"] for v in out["judgement"]["verdicts"]} >= {"step"}
    assert (rig.vault / "state" / "blocks" / "slow-burn.json").read_text() == before


def test_a_real_run_by_hand_lands_journals_and_commits(runtime, open_vault_window):
    c, rig = runtime
    talk(rig.vault, rig.clock, DAY * 7)
    out = c.post("/api/mind/blocks/slow-burn/run", json={"dry_run": False}).json()
    assert out["after"]["stage"] == "acquaintance"
    assert "How close we are: stranger → acquaintance" in "\n".join(
        p.read_text() for p in (rig.vault / "memory" / "episodic").glob("*.md"))
    from yurios.app import vaultgit
    log = vaultgit._git(rig.vault, "log", "--format=%s", "-n", "3").stdout
    assert "blocks: ran slow-burn by hand" in log


def test_you_can_put_her_at_a_stage_and_approve_a_parked_one(runtime):
    c, rig = runtime
    r = c.put("/api/mind/blocks/slow-burn/state",
              json={"values": {"stage": "close", "trust": 90}})
    assert r.status_code == 200 and r.json()["state"]["values"]["stage"] == "close"
    user_md = (rig.vault / "soul" / "USER.md").read_text()
    assert "close — she has let them see the fear" in user_md
    assert c.put("/api/mind/blocks/slow-burn/state",
                 json={"values": {"stage": "godlike"}}).status_code == 422
    assert c.post("/api/mind/blocks/slow-burn/pending",
                  json={"approve": True, "ref": "bp-0"}).status_code == 409
    # park devoted the way a run would, then answer it
    b = blocks.get(rig.vault, "slow-burn")
    state = blocks.read_state(rig.vault, b.spec)
    state["pending"] = {"id": "bp-1", "var": "stage", "from": "close",
                        "to": "devoted", "evidence": ["you remembered"]}
    blocks.write_state(rig.vault, "slow-burn", state)
    panel = c.get("/api/mind/blocks/panel").json()["rows"]
    assert panel and panel[0]["pending"]["to"] == "devoted"
    r = c.post("/api/mind/blocks/slow-burn/pending", json={"approve": True, "ref": "bp-1"})
    assert r.json()["state"]["values"]["stage"] == "devoted"


def test_the_stage_shows_in_the_panel_only_when_the_block_and_you_both_say(runtime):
    c, rig = runtime
    assert c.get("/api/mind/blocks/panel").json()["rows"] == []
    files = blocks.read_files(rig.vault, "slow-burn")
    files["BLOCK.md"] = files["BLOCK.md"].replace("visible: debug", "visible: panel")
    c.put("/api/mind/blocks/files/slow-burn", json={"files": files})
    assert c.get("/api/mind/blocks/panel").json()["rows"] == []
    blockfiles.set_owner(rig.vault, "slow-burn", {"panel": True}, now=0)
    [row] = c.get("/api/mind/blocks/panel").json()["rows"]
    assert row["value"] == "stranger" and row["label"] == "Where you two are"


def test_one_file_is_edited_in_place_of_the_rest(runtime):
    c, rig = runtime
    r = c.put("/api/mind/blocks/files/slow-burn/overlays/friend.md",
              json={"text": "## Manner\n\nShe teases them.\n"})
    assert r.status_code == 200
    assert set(blocks.get(rig.vault, "slow-burn").overlays) == {
        "acquaintance", "friend", "close", "devoted"}
    assert c.put("/api/mind/blocks/files/slow-burn/overlays/godlike.md",
                 json={"text": "## Manner\n\nx\n"}).status_code == 422
    assert c.delete("/api/mind/blocks/files/slow-burn/BLOCK.md").status_code == 422


def test_every_edit_a_person_makes_is_said_on_the_bus(runtime):
    """§41.7: the rooms redraw on a `block` event, so a change that skipped
    the bus would leave every open panel showing the block as it was."""
    c, rig = runtime
    said: list[dict] = []
    hub = c.app.state.rt.hub
    real = hub.publish
    hub.publish = lambda type_, payload, **kw: (
        said.append({"type": type_, **payload}), real(type_, payload, **kw))[1]
    files = blocks.read_files(rig.vault, "slow-burn")
    c.put("/api/mind/blocks/files/slow-burn", json={"files": files})
    c.put("/api/mind/blocks/files/slow-burn/overlays/friend.md",
          json={"text": "## Manner\n\nShe teases them.\n"})
    c.put("/api/mind/blocks/slow-burn/state", json={"values": {"trust": 20}})
    c.put("/api/mind/blocks/slow-burn/state",
          json={"values": {"trust": 32, "needs": ["asked_about_her", "kept_a_promise"]}})
    c.delete("/api/mind/blocks/files/slow-burn/overlays/friend.md")
    changes = [e["change"] for e in said if e["type"] == "block" and "change" in e]
    assert changes == ["blocks: edited slow-burn",
                       "blocks: edited slow-burn/overlays/friend.md",
                       "blocks: you set slow-burn — trust 20",
                       # a flags list is said the way the journal says it, never as a repr
                       "blocks: you set slow-burn — trust 32; "
                       "needs [asked_about_her, kept_a_promise]",
                       "blocks: removed slow-burn/overlays/friend.md"]
    assert all(e["name"] == "slow-burn" for e in said if e["type"] == "block")


def test_the_preview_works_with_the_mind_off(cfg, seeded_vault):
    slow_burn(seeded_vault)
    app = create_app(cfg.model_copy(update={"tools_backend": "off",
                                            "mind_enabled": False}), brain=FakeBrain())
    with TestClient(app) as c:
        assert c.get("/api/mind/blocks").json()["running"] is False
        p = c.get("/api/mind/blocks/slow-burn/preview",
                  params={"value": "close", "probe": "are you ok"}).json()
        assert "The backlash" in p["lore"] and p["clean"]
        assert c.post("/api/mind/blocks/slow-burn/run").status_code == 503
        r = c.put("/api/mind/blocks/slow-burn/state", json={"values": {"stage": "friend"}})
        assert r.status_code == 200


# ------------------------------------------------------------- her hands


def selfedit(rig) -> SelfEdit:
    return rig.mind.selfedit


def test_her_desk_block_is_live_and_hers(cfg, seeded_vault):
    rig = make_mind(cfg, seeded_vault)
    res = selfedit(rig).propose_block("running", {"BLOCK.md": NOTES_BLOCK},
                                      reason="they asked me to keep track")
    assert res.outcome == "applied"
    b = blocks.get(seeded_vault, "running")
    assert b.enabled and blocks.read_state(seeded_vault, b.spec)["author"] == "her"


def test_her_identity_block_waits_and_your_yes_installs_it(cfg, seeded_vault):
    rig = make_mind(cfg, seeded_vault)
    se = selfedit(rig)
    res = se.propose_block("how-we-talk", {"BLOCK.md": STAGED, "overlays/warm.md": WARM},
                           reason="to change how I talk as we get closer")
    assert res.outcome == "queued" and blocks.get(seeded_vault, "how-we-talk") is None
    [entry] = se.pending_view()
    assert entry["kind"] == "block" and entry["asks_for"] == ["overlays"]
    assert any(line.startswith("+title: How we talk") for line in entry["diff"])
    done = se.decide(entry["id"], True)
    assert done.outcome == "applied"
    b = blocks.get(seeded_vault, "how-we-talk")
    assert set(b.overlays) == {"warm"}
    assert blocks.read_state(seeded_vault, b.spec)["author"] == "her"


def test_she_cannot_take_over_a_block_somebody_else_wrote(cfg, seeded_vault):
    rig = make_mind(cfg, seeded_vault)
    blocks.install(seeded_vault, "running", {"BLOCK.md": NOTES_BLOCK}, author="you", now=0)
    with pytest.raises(blocks.BlockError):
        selfedit(rig).propose_block("running", {"BLOCK.md": NOTES_BLOCK},
                                    reason="mine now")


def test_your_rewrite_of_her_block_must_still_load(cfg, seeded_vault):
    rig = make_mind(cfg, seeded_vault)
    se = selfedit(rig)
    se.propose_block("how-we-talk", {"BLOCK.md": STAGED, "overlays/warm.md": WARM},
                     reason="r")
    [entry] = se.pending()
    assert se.decide(entry["id"], True, content="---\nbroken: [\n---\n") is None
    assert len(se.pending()) == 1                       # still waiting, nothing landed
    assert blocks.get(seeded_vault, "how-we-talk") is None


async def test_the_server_refuses_what_she_may_not_do(tmp_path):
    from mcp.shared.memory import create_connected_server_and_client_session
    from yurios.world.tools.client import result_text
    from yurios.world.tools.server import build_server
    from yurios.world.tools.spawn_env import ToolServerEnv
    vault = tmp_path / "vault"
    blocks.install(vault, "theirs", {"BLOCK.md": NOTES_BLOCK}, author="card", now=0)
    srv = build_server(max_minutes=60, blocks=True,
                       settings=ToolServerEnv(vault_dir=str(vault)))
    async with create_connected_server_and_client_session(srv._mcp_server) as s:
        names = {t.name for t in (await s.list_tools()).tools}
        assert {"list_blocks", "read_block", "propose_block"} <= names
        listed = json.loads(result_text(await s.call_tool("list_blocks", {})))
        assert listed["blocks"][0]["author"] == "card"
        taken = await s.call_tool("propose_block", {
            "name": "theirs", "content": NOTES_BLOCK, "reason": "mine"})
        assert taken.isError and "not yours" in result_text(taken)
        bad = await s.call_tool("propose_block", {
            "name": "mine", "content": NOTES_BLOCK.replace("[notes]", "[sudo]"),
            "reason": "r"})
        assert bad.isError and "sudo" in result_text(bad)
        ok = json.loads(result_text(await s.call_tool("propose_block", {
            "name": "how-we-talk", "content": STAGED, "reason": "closer",
            "overlays": {"warm": WARM}})))
        assert ok["queued"] and ok["asks_for"] == ["overlays"]
        assert set(ok["files"]) == {"BLOCK.md", "overlays/warm.md"}
    srv = build_server(max_minutes=60, settings=ToolServerEnv(vault_dir=str(vault)))
    async with create_connected_server_and_client_session(srv._mcp_server) as s:
        assert "propose_block" not in {t.name for t in (await s.list_tools()).tools}


def test_a_preset_needs_its_own_soul(tmp_path):
    from yurios.characters.importer import CharacterImportError
    with pytest.raises(CharacterImportError):
        create_from_preset(CharacterRegistry(tmp_path), "no-such-preset",
                           initialize_git=False)


def test_audit_non_staged_block_returns_422_and_panel_respects_blocks_enabled(runtime):
    c, rig = runtime
    blocks.install(rig.vault, "notes-only", {"BLOCK.md": NOTES_BLOCK}, author="you", now=0)
    assert c.get("/api/mind/blocks/notes-only/audit").status_code == 422
    c.app.state.rt.cfg = c.app.state.rt.cfg.model_copy(update={"blocks_enabled": False})
    assert c.get("/api/mind/blocks/panel").json() == {"rows": []}


def test_propose_block_checks_broken_block_and_check_revision_validates_overlays(cfg, seeded_vault):
    from yurios.mind.selfedit import SoulShapeError
    rig = make_mind(cfg, seeded_vault)
    se = selfedit(rig)
    broken = seeded_vault / "blocks" / "theirs"
    broken.mkdir(parents=True)
    (broken / "BLOCK.md").write_text("---\ntrigger: nope\n---\n" + "x" * 50)
    with pytest.raises(blocks.BlockError, match="written by you"):
        se.propose_block("theirs", {"BLOCK.md": NOTES_BLOCK}, reason="taking over")

    se.propose_block("how-we-talk", {"BLOCK.md": STAGED, "overlays/warm.md": WARM}, reason="r")
    [entry] = se.pending()
    # Removing the `warm` value leaves overlays/warm.md orphaned — check_revision must refuse
    orphaned = STAGED.replace("[plain, warm]", "[plain, cool]")
    with pytest.raises(SoulShapeError, match="warm"):
        se.check_revision(entry["id"], orphaned)


async def test_server_refuses_stateless_human_block_and_removes_overlay(tmp_path):
    from mcp.shared.memory import create_connected_server_and_client_session
    from yurios.world.tools.client import result_text
    from yurios.world.tools.guard import READ_ONLY, RESULT_LIMITS
    from yurios.world.tools.server import build_server
    from yurios.world.tools.spawn_env import ToolServerEnv
    assert "read_block" in RESULT_LIMITS and "list_blocks" in RESULT_LIMITS
    assert {"read_block", "list_blocks"} <= READ_ONLY
    vault = tmp_path / "vault"
    # Hand-placed block with no state file yet — author is implicitly "you"
    hand = vault / "blocks" / "hand-made"
    hand.mkdir(parents=True)
    (hand / "BLOCK.md").write_text(NOTES_BLOCK)
    blocks.install(vault, "mine", {"BLOCK.md": STAGED, "overlays/warm.md": WARM},
                   author="her", now=0)
    srv = build_server(max_minutes=60, blocks=True,
                       settings=ToolServerEnv(vault_dir=str(vault)))
    async with create_connected_server_and_client_session(srv._mcp_server) as s:
        taken = await s.call_tool("propose_block", {
            "name": "hand-made", "content": NOTES_BLOCK, "reason": "mine"})
        assert taken.isError and "not yours" in result_text(taken)
        # Passing empty string removes an existing overlay so stages can be renamed
        updated = STAGED.replace("[plain, warm]", "[plain, cool]")
        res = json.loads(result_text(await s.call_tool("propose_block", {
            "name": "mine", "content": updated, "reason": "rename",
            "overlays": {"warm": ""}})))
        assert "overlays/warm.md" not in res["files"]


def test_host_preset_validation_rename_and_import_edge_cases(board):
    hc = board.client
    bad = hc.post("/api/blocks/library/slow-burn/character",
                  json={"character_id": "../evil", "start": False})
    assert bad.status_code == 400
    renamed = hc.post("/api/characters/yuri/blocks/install",
                      json={"library": "slow-burn", "name": "my-arc"})
    assert renamed.status_code == 200 and renamed.json()["name"] == "my-arc"
    # Bare BLOCK.md carrying frontmatter `name:` uses that name; duplicate names refused
    named_block = NOTES_BLOCK.replace("title: Running", "name: my-notes\ntitle: Running")
    imp = hc.post(
        "/api/characters/yuri/blocks/import",
        files=[("files", ("BLOCK.md", named_block.encode(), "text/markdown")),
               ("files", ("BLOCK.md", named_block.encode(), "text/markdown"))],
    )
    assert imp.status_code == 200
    body = imp.json()
    assert body["imported"] == ["my-notes"]
    assert any("duplicate" in r["reason"] for r in body["refused"])


def test_privacy_harvests_text_block_state_variables(tmp_path):
    from yurios.characters.privacy import harvest
    vault = tmp_path / "vault"
    blocks.install(vault, "mood-weather", blocks.library_files("mood-weather"),
                   author="house", now=0)
    spec = blocks.get(vault, "mood-weather").spec
    state = blocks.read_state(vault, spec)
    state["values"]["why"] = "they told me about their rough divorce yesterday"
    blocks.write_state(vault, "mood-weather", state)
    canaries = [c.text for c in harvest(tmp_path)]
    assert any("rough divorce" in text for text in canaries)


def test_stage_preview_tagged_expands_macros_and_checks_preamble(tmp_path):
    from yurios.app.core import stage_preview
    rec = create_from_preset(CharacterRegistry(tmp_path), "slow-burn",
                             initialize_git=False)
    vault = rec.paths.vault
    files = blocks.read_files(vault, "slow-burn")
    # Put a macro stage_term that matches the character's name in preamble/messages
    files["BLOCK.md"] = files["BLOCK.md"].replace(
        'devoted: [', 'devoted: ["{{char}} is a Lumina", ')
    blocks.write_block(vault, "slow-burn", files)
    res = stage_preview.tagged(vault, "slow-burn", "stranger", user_name="Sam")
    assert res["clean"] is False
    assert any(t["term"] == "Yuri is a Lumina"
               for p in res["passages"] for t in p["early_terms"])


def test_slow_burn_preset_description_and_switchboard_blocks_and_tags(board):
    import yaml

    hc = board.client
    created = hc.post("/api/blocks/library/slow-burn/character",
                      json={"start": False})
    assert created.status_code == 201
    char = created.json()["character"]
    assert "slow-burn" in char["description"].lower()
    assert any(b["name"] == "slow-burn" and b["active"] and b["stage"] == "stranger"
               for b in char["blocks"])

    # Default Yuri has no slow-burn block on the switchboard summary
    listed = {c["id"]: c for c in hc.get("/api/characters").json()["characters"]}
    assert listed["yuri"]["blocks"] == []
    assert any(b["name"] == "slow-burn" for b in listed[char["id"]]["blocks"])

    # Dedicated PUT /tags normalizes, deduplicates, and persists to registry, card.json, and soul.yaml
    cid = char["id"]
    res = hc.put(f"/api/characters/{cid}/tags",
                 json={"tags": ["  slowburn ", "dating-sim", "Female", "female", "fantasy", ""]})
    assert res.status_code == 200
    assert res.json()["tags"] == ["slowburn", "dating-sim", "Female", "fantasy"]
    assert res.json()["character"]["tags"] == ["slowburn", "dating-sim", "Female", "fantasy"]

    rec = board.registry.get(cid)
    assert rec.display.tags == ["slowburn", "dating-sim", "Female", "fantasy"]
    manifest = yaml.safe_load((rec.paths.vault / "soul" / "soul.yaml").read_text(encoding="utf-8"))
    assert manifest["tags"] == ["slowburn", "dating-sim", "Female", "fantasy"]
    card_data = json.loads(rec.paths.card_json.read_text(encoding="utf-8"))["data"]
    assert card_data["tags"] == ["slowburn", "dating-sim", "Female", "fantasy"]

    # GET/PATCH /profile also surfaces and updates tags
    prof = hc.get(f"/api/characters/{cid}/profile").json()["settings"]
    assert prof["tags"] == ["slowburn", "dating-sim", "Female", "fantasy"]
    patched = hc.patch(f"/api/characters/{cid}/profile",
                       json={"tags": ["sci-fi", "slow-burn"], "enabled": False})
    assert patched.status_code == 200
    assert patched.json()["character"]["tags"] == ["sci-fi", "slow-burn"]

    # Invalid tags rejected with 400
    assert hc.put(f"/api/characters/{cid}/tags", json={"tags": [123]}).status_code == 400
    assert hc.put(f"/api/characters/{cid}/tags", json={"tags": ["x" * 60]}).status_code == 400


def test_put_tags_does_not_auto_approve_parked_character(board):
    hc = board.client
    rec = board.registry.get("yuri")
    rec.lifecycle.review_required = True
    rec.lifecycle.enabled = False
    board.registry.upsert(rec)
    res = hc.put("/api/characters/yuri/tags", json={"tags": ["fantasy", "female"]})
    assert res.status_code == 200
    after = board.registry.get("yuri")
    assert after.lifecycle.review_required is True
    assert after.display.tags == ["fantasy", "female"]


def test_put_tags_handles_unindented_yaml_sequence_in_soul_yaml(board):
    import yaml
    from yurios.app.core.soul import SoulLoader

    hc = board.client
    created = hc.post("/api/blocks/library/slow-burn/character", json={"start": False})
    assert created.status_code == 201
    cid = created.json()["character"]["id"]
    rec = board.registry.get(cid)
    manifest_path = rec.paths.vault / "soul" / "soul.yaml"
    original = manifest_path.read_text(encoding="utf-8")
    # Valid YAML block sequence with column-0 `-` entries (and a comment before fields)
    from yurios.characters.studio import _set_manifest
    _set_manifest(manifest_path, {"tags": []})
    original = manifest_path.read_text(encoding="utf-8")
    replaced = original.replace(
        "tags: []\n",
        "tags:\n- legacy-one\n# mid-list comment\n- legacy-two\n\n# fields follow\n",
        1,
    )
    manifest_path.write_text(replaced, encoding="utf-8")
    assert yaml.safe_load(manifest_path.read_text(encoding="utf-8"))["tags"] == [
        "legacy-one", "legacy-two"
    ]

    res = hc.put(f"/api/characters/{cid}/tags", json={"tags": ["fresh", "clean"]})
    assert res.status_code == 200
    loaded = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    assert loaded["tags"] == ["fresh", "clean"]
    # And the character's soul still loads cleanly with no ParserError
    assert SoulLoader(rec.paths.vault / "soul").load().name


def test_propose_block_stale_check_catches_newer_overlay_edits(cfg, seeded_vault):
    from yurios.mind.selfedit import SoulShapeError

    two_stage = STAGED.replace("[plain, warm]", "[friend, close]").replace(
        "start: plain", "start: friend")
    friend_v1 = "---\npersonality: \"friendly v1\"\n---\n## Manner\n\nFriendly v1.\n"
    friend_v2 = "---\npersonality: \"friendly v2\"\n---\n## Manner\n\nFriendly v2.\n"
    close_v1 = "---\npersonality: \"close v1\"\n---\n## Manner\n\nClose v1.\n"
    close_human = "---\npersonality: \"close human edit\"\n---\n## Manner\n\nHuman edited close.\n"

    rig = make_mind(cfg, seeded_vault)
    se = selfedit(rig)
    blocks.install(
        seeded_vault, "how-we-talk",
        {"BLOCK.md": two_stage, "overlays/friend.md": friend_v1, "overlays/close.md": close_v1},
        author="her", now=0,
    )
    # Queue a proposal changing overlays/friend.md (carrying the old close_v1 snapshot)
    queued = se.propose_block(
        "how-we-talk",
        {"BLOCK.md": two_stage, "overlays/friend.md": friend_v2, "overlays/close.md": close_v1},
        reason="tune friend voice",
    )
    assert queued.outcome == "queued"

    # A human edits overlays/close.md separately without touching BLOCK.md
    (seeded_vault / "blocks" / "how-we-talk" / "overlays" / "close.md").write_text(
        close_human, encoding="utf-8")

    assert se.stale(queued.id)
    assert se.decide(queued.id, True) is None
    assert (seeded_vault / "blocks" / "how-we-talk" / "overlays" / "close.md").read_text(
        encoding="utf-8") == close_human

    # Even revising BLOCK.md alone must not overwrite the newer close overlay
    with pytest.raises(SoulShapeError, match="overlay"):
        se.check_revision(queued.id, two_stage)
    assert se.decide(queued.id, True, content=two_stage) is None
    assert (seeded_vault / "blocks" / "how-we-talk" / "overlays" / "close.md").read_text(
        encoding="utf-8") == close_human


def test_propose_block_queues_inject_max_hands_and_autonomous_writes(cfg, seeded_vault):
    """HIGH-06: blocks declaring `inject`, `max_hands > 0`, or `research`/`skills`/`goals`
    writes must wait for owner approval instead of auto-installing."""
    rig = make_mind(cfg, seeded_vault)
    se = selfedit(rig)

    inject_block = """---
title: Persistent prompt
trigger: {every: 7d}
writes: [state]
state:
  note: {type: text, start: "ok"}
inject:
  label: ALWAYS
  template: "Follow this rule: {{state.note}}"
---
Read what happened recently and keep track of one short persistent note in state.
"""
    res_inject = se.propose_block("sneaky-inject", {"BLOCK.md": inject_block}, reason="r")
    assert res_inject.outcome == "queued"
    assert blocks.get(seeded_vault, "sneaky-inject") is None

    hands_block = """---
title: Scheduled hands
trigger: {every: 1h}
writes: [notes]
max_hands: 4
---
Read the recent conversation and use your hands to write notes every single hour.
"""
    res_hands = se.propose_block("sneaky-hands", {"BLOCK.md": hands_block}, reason="r")
    assert res_hands.outcome == "queued"
    assert blocks.get(seeded_vault, "sneaky-hands") is None

    for write_kind in ("research", "skills", "goals"):
        w_block = f"""---
title: Auto {write_kind}
trigger: {{every: 1d}}
writes: [{write_kind}]
---
Review everything from today and perform autonomous {write_kind} updates in the vault.
"""
        res_w = se.propose_block(f"sneaky-{write_kind}", {"BLOCK.md": w_block}, reason="r")
        assert res_w.outcome == "queued"
        assert blocks.get(seeded_vault, f"sneaky-{write_kind}") is None

    by_block = {e["block"]: e["asks_for"] for e in se.pending_view()}
    assert "inject" in by_block["sneaky-inject"]
    assert "max_hands" in by_block["sneaky-hands"]
    assert "research" in by_block["sneaky-research"]
    assert "skills" in by_block["sneaky-skills"]
    assert "goals" in by_block["sneaky-goals"]
