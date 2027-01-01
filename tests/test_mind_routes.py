"""/api/mind (SPEC §24.3) — the inner-life surface, wired through the app.

The routes read *through* the mind's own stores; the one write path (a
self-edit decision) is only a signal the loop consumes on its next tick.
"""
from __future__ import annotations

import asyncio
import os

import pytest

pytest.importorskip("fastapi")
from starlette.testclient import TestClient            # noqa: E402

from yurios.desktop.voice.backends.fakes import FakeBrain     # noqa: E402
from yurios.mind.util import day_of                           # noqa: E402
from yurios.world.main import create_app                      # noqa: E402

from .conftest import make_mind                        # noqa: E402


@pytest.fixture
def client_with_mind(cfg, seeded_vault):
    """A served app (FakeBrain keeps voice cheap) with a REAL mind attached —
    the same object shape start_async builds over the real brain."""
    app_cfg = cfg.model_copy(update={"tools_backend": "off",
                                     "mind_enabled": False})
    app = create_app(app_cfg, brain=FakeBrain())
    rig = make_mind(cfg, seeded_vault)
    with TestClient(app) as c:
        rt = c.app.state.rt
        rt.mind = rig.mind
        rt.signals = rig.mind.bus
        yield c, rig


def test_api_mind_snapshot(client_with_mind):
    c, rig = client_with_mind
    snap = c.get("/api/mind").json()
    assert snap["state"] in ("ENGAGED", "IDLE", "DORMANT", "DREAM")
    assert "budget" in snap and snap["budget"]["daily_tokens"] > 0
    assert "pending_edits" in snap and "goals" in snap
    assert snap["handed"] == [] and snap["inbox_wake"] is True     # §34.6


def test_spoke_first_counts_every_line_she_opened_today(client_with_mind):
    """The panel's "spoke first" is the chat column's own tag, counted: an
    arrival greeting opens the conversation without spending Gate 2, so the
    reach-out tally alone read 0 beside a line marked "she spoke first"."""
    c, rig = client_with_mind
    rt = c.app.state.rt
    rt.post_message("assistant", "You're up early again.", proactive=True)
    rt.post_message("user", "couldn't sleep")
    rt.post_message("assistant", "Tea?")
    rt.transcript.append({"id": "yesterday", "role": "assistant", "text": "night",
                          "ts": "1999-12-31T23:59:00", "proactive": True})
    snap = c.get("/api/mind").json()
    assert snap["spoke_first_today"] == 1
    assert snap["interrupts_today"] == 0
    assert snap["interrupts_per_day"] == rig.mind.cfg.mind_max_interrupts_per_day


def test_yesterdays_reach_outs_are_not_todays(client_with_mind):
    """Only a reach-out rolls Gate 2's count over, so a quiet morning still
    holds yesterday's — the snapshot must read that as zero."""
    c, rig = client_with_mind
    rig.mind.interrupts = {"date": "1999-12-31", "count": 2}
    assert c.get("/api/mind").json()["interrupts_today"] == 0
    rig.mind.interrupts = {"date": day_of(rig.clock.now()), "count": 2}
    assert c.get("/api/mind").json()["interrupts_today"] == 2


async def test_the_snapshot_says_when_the_next_heartbeat_is_due(
        client_with_mind, monkeypatch):
    c, rig = client_with_mind
    assert c.get("/api/mind").json()["next_tick_at"] is None   # never slept yet
    slept: list[float] = []

    async def stop(seconds, *, wake=None):
        slept.append(seconds)
        raise asyncio.CancelledError

    monkeypatch.setattr(rig.clock, "sleep", stop)
    with pytest.raises(asyncio.CancelledError):
        await rig.mind.run()
    assert slept and rig.mind.next_tick_at == rig.clock.now() + slept[-1]
    assert rig.mind.snapshot()["next_tick_at"] == rig.mind.next_tick_at


def test_the_snapshot_names_each_goal_desk(client_with_mind):
    """The inner-life panel opens workspace/goals/<id>.md (SPEC §22.3, §24.3)
    through the existing desk route, so the snapshot must name that path
    rather than the browser inventing it."""
    c, rig = client_with_mind
    goal = rig.mind.goals.add("show you what I mean", kind="task")
    row = next(g for g in c.get("/api/mind").json()["goals"] if g["id"] == goal.id)
    assert row["desk"] == f"goals/{goal.id}.md"
    assert c.get("/api/mind/workspace/file",
                 params={"path": row["desk"]}).status_code == 404
    rig.mind.workspace.write(row["desk"], "the almost\n")
    assert c.get("/api/mind/workspace/file",
                 params={"path": row["desk"]}).json()["text"] == "the almost\n"


def test_workspace_routes_list_read_and_write_through_the_desk(client_with_mind, monkeypatch):
    c, rig = client_with_mind
    events = []
    monkeypatch.setattr(c.app.state.rt.hub, "publish",
                        lambda type_, payload: events.append((type_, payload)))
    rig.mind.workspace.write("research/field-notes.md", "first observation")

    files = c.get("/api/mind/workspace").json()["files"]
    assert {entry["path"] for entry in files} >= {"research", "research/field-notes.md"}
    assert c.get("/api/mind/workspace/file", params={"path": "research/field-notes.md"}).json(
    )["text"] == "first observation\n"

    saved = c.put("/api/mind/workspace/file", json={
        "path": "research/field-notes.md", "text": "revised observation"})
    assert saved.status_code == 200
    assert rig.mind.workspace.read("research/field-notes.md") == "revised observation\n"
    assert rig.mind._desk_notes[-1] == "wrote myself a note: research/field-notes.md"
    assert [type_ for type_, _payload in events] == ["workspace"]
    event = events[0][1]
    assert event["action"] == "write" and event["path"] == "research/field-notes.md"
    assert event["bytes"] == len("revised observation\n")
    assert event["dir"] is False and event["mtime"] > 0
    assert c.get("/api/mind/workspace/file", params={"path": "../soul/USER.md"}).status_code == 400


def test_soul_volume_previews_current_files_without_mind_or_workspace(cfg, seeded_vault):
    soul = seeded_vault / "soul"
    (soul / "EXTRA.md").write_text("# A custom identity\n", encoding="utf-8")
    (soul / "soul.yaml").write_text(
        "fields:\n  description: EXTRA.md#Identity\n", encoding="utf-8")
    retired = soul / "onboarded" / "BOOTSTRAP.done.md"
    retired.parent.mkdir()
    (soul / "BOOTSTRAP.md").rename(retired)
    outside = seeded_vault / "outside.md"
    outside.write_text("outside the SOUL", encoding="utf-8")
    (soul / "LINK.md").symlink_to(outside)
    app = create_app(cfg.model_copy(update={"tools_backend": "off", "mind_enabled": False,
                                           "workspace_enabled": False}), brain=FakeBrain())
    with TestClient(app) as c:
        assert c.get("/api/mind/workspace").status_code == 409
        response = c.get("/api/mind/soul")
        assert response.headers["cache-control"] == "no-store"
        files = {file["path"]: file for file in response.json()["files"]}
        assert {"CONSTITUTION.md", "PERSONA.md", "USER.md", "soul.yaml",
                "onboarded/BOOTSTRAP.done.md"} <= files.keys()
        assert not {"BOOTSTRAP.md", "LINK.md"} & files.keys()
        assert files["EXTRA.md"] == {
            "path": "EXTRA.md", "description": "Supplies description in soul.yaml.",
            "mtime": (soul / "EXTRA.md").stat().st_mtime, "bytes": 20,
        }
        for name in ("PERSONA.md", "USER.md", "onboarded/BOOTSTRAP.done.md"):
            preview = c.get("/api/mind/soul/file", params={"path": name}).json()
            assert preview["text"] == (soul / name).read_text(encoding="utf-8")
            assert preview["mtime"] == files[name]["mtime"]
        for name in ("LINK.md", "../outside.md", str(outside), "onboarded/../USER.md"):
            assert c.get("/api/mind/soul/file", params={"path": name}).status_code == 404
        assert c.put("/api/mind/soul/file", params={"path": "PERSONA.md"}).status_code == 405


def test_research_routes_list_and_read_sources_without_exposing_paths(client_with_mind):
    c, rig = client_with_mind
    source = rig.mind.vault.vault / "knowledge" / "reference" / "web-rain.md"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text("# Rain\n\nSource: https://example.test/rain\n", encoding="utf-8")

    assert c.get("/api/mind/research").json()["files"][0]["name"] == "web-rain.md"
    assert c.get("/api/mind/research/file", params={"name": "web-rain.md"}).json()[
        "text"].startswith("# Rain")
    assert c.get("/api/mind/research/file", params={"name": "../USER.md"}).status_code == 400


def test_the_research_list_pages_newest_first_with_the_whole_total(client_with_mind):
    """The inner-life shelf asks for 20 at a time (SPEC §24.3); the files
    volume asks for no limit and still gets the whole shelf."""
    c, rig = client_with_mind
    root = rig.mind.vault.vault / "knowledge" / "reference"
    root.mkdir(parents=True, exist_ok=True)
    for i in range(25):
        path = root / f"doc-{i:02d}.md"
        path.write_text(f"# {i}\n", encoding="utf-8")
        os.utime(path, (1_700_000_000 + i, 1_700_000_000 + i))
    (root / ".hidden").write_text("x", encoding="utf-8")

    first = c.get("/api/mind/research", params={"offset": 0, "limit": 20}).json()
    assert first["total"] == 25 and len(first["files"]) == 20
    assert first["files"][0] == {"name": "doc-24.md", "bytes": 5,
                                 "mtime": 1_700_000_024}
    second = c.get("/api/mind/research", params={"offset": 20, "limit": 20}).json()
    assert [f["name"] for f in second["files"]] == [f"doc-{i:02d}.md" for i in range(4, -1, -1)]
    assert second["total"] == 25

    whole = c.get("/api/mind/research").json()
    assert len(whole["files"]) == 25 and whole["total"] == 25
    assert c.get("/api/mind/research", params={"limit": 0}).status_code == 422
    assert c.get("/api/mind/research", params={"offset": -1}).status_code == 422

    opened = c.get("/api/mind/research/file", params={"name": "doc-03.md"}).json()
    assert opened["text"] == "# 3\n" and opened["mtime"] == 1_700_000_003


def test_a_document_you_upload_lands_on_the_shelf_for_the_tick(client_with_mind, monkeypatch):
    """The drop folder from a browser (SPEC §20.1): onto the shelf, priced,
    committed under its own name, and announced — but not read in the request."""
    c, rig = client_with_mind
    events = []
    monkeypatch.setattr(c.app.state.rt.hub, "publish",
                        lambda type_, payload: events.append((type_, payload)))
    commits = []
    monkeypatch.setattr(rig.mind.vault, "commit_if_dirty",
                        lambda message, now=False: commits.append((message, now)))

    r = c.post("/api/mind/research",
               files={"file": ("tea notes.md", b"# Tea\n\nGyokuro is shaded.\n",
                               "text/markdown")})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["name"] == "tea_notes.md" and body["calls"] >= 1
    assert (rig.mind.knowledge.reference / "tea_notes.md").read_text().startswith("# Tea")
    assert rig.mind.knowledge.pending_docs() == ["tea_notes.md"]
    assert commits == [("user: put tea_notes.md on the shelf", True)]
    assert events == [("shelf", {"action": "add", **body})]
    assert c.get("/api/mind/research").json()["files"][0]["name"] == "tea_notes.md"


def test_an_uploaded_pdf_lands_as_the_md_of_its_text(client_with_mind):
    pytest.importorskip("pypdf")
    from .pdfs import make_pdf
    c, rig = client_with_mind
    pdf = make_pdf([["Gyokuro is shaded for three weeks."]], title="Tea")
    r = c.post("/api/mind/research",
               files={"file": ("tea.pdf", pdf, "application/pdf")})
    assert r.status_code == 200, r.text
    assert r.json()["name"] == "tea.md"
    text = (rig.mind.knowledge.reference / "tea.md").read_text()
    assert text.startswith("# Tea\n\n[page 1]\n\nGyokuro")
    assert rig.mind.knowledge.shelf() == ["tea.md"], "the PDF itself is not kept"


@pytest.mark.parametrize("filename,data,status", [
    ("paper.docx", b"PK\x03\x04", 415),
    ("web-rain.md", b"text", 409),
    ("blank.md", b"", 400),
])
def test_an_upload_the_shelf_will_not_take_says_why(client_with_mind, filename, data, status):
    c, rig = client_with_mind
    r = c.post("/api/mind/research", files={"file": (filename, data, "text/plain")})
    assert r.status_code == status
    assert r.json()["detail"]
    assert rig.mind.knowledge.shelf() == []


def test_a_document_handed_to_her_desk_lands_in_the_inbox_and_tells_her(
        client_with_mind, monkeypatch):
    """§34.6: not the shelf — on her desk, unindexed, with a `handed` signal."""
    pytest.importorskip("pypdf")
    from .pdfs import make_pdf
    c, rig = client_with_mind
    events = []
    monkeypatch.setattr(c.app.state.rt.hub, "publish",
                        lambda type_, payload: events.append((type_, payload)))
    pdf = make_pdf([["Revenue rose 12% on the tea line."]], title="Q3")
    r = c.post("/api/mind/workspace/inbox",
               files={"file": ("Q3 numbers.pdf", pdf, "application/pdf")})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["path"] == "inbox/Q3_numbers.md"
    assert body["noticed"] is True and body["wakes"] is True
    assert body["replaced"] is False
    assert rig.mind.workspace.read("inbox/Q3_numbers.md").startswith("# Q3")
    assert rig.mind.knowledge.shelf() == [], "the desk is not the shelf"
    sigs = [s for s in rig.mind.bus.next(0)[0] if s.type == "handed"]
    assert [(s.payload["path"], s.payload["name"]) for s in sigs] == [
        ("inbox/Q3_numbers.md", "Q3 numbers.pdf")]
    assert [t for t, _ in events] == ["workspace"]


def test_a_quiet_inbox_says_she_will_not_wake_for_it(client_with_mind):
    c, rig = client_with_mind
    rig.mind.cfg.mind_inbox_wake = False
    c.app.state.rt.cfg.mind_inbox_wake = False
    r = c.post("/api/mind/workspace/inbox",
               files={"file": ("note.md", b"# hi\n", "text/markdown")})
    assert r.json()["wakes"] is False and r.json()["noticed"] is True


def test_the_desk_says_why_it_will_not_take_a_document(client_with_mind):
    c, rig = client_with_mind
    r = c.post("/api/mind/workspace/inbox",
               files={"file": ("report.docx", b"PK", "application/octet-stream")})
    assert r.status_code == 415
    rig.mind.workspace.max_file_bytes = 10
    r = c.post("/api/mind/workspace/inbox",
               files={"file": ("long.md", b"x" * 100, "text/markdown")})
    assert r.status_code == 413 and "shelf" in r.json()["detail"]
    sigs = [s for s in rig.mind.bus.next(0)[0] if s.type == "handed"]
    assert sigs == [], "nothing she was told about"


async def test_api_journal_serves_her_day(client_with_mind):
    c, rig = client_with_mind
    await rig.mind.journal.write("reorganised the shelf")
    days = c.get("/api/mind/journal?days=2").json()["days"]
    assert days and days[0]["entries"]
    entry = days[0]["entries"][-1]
    assert entry["hers"] is True and "reorganised the shelf" in entry["text"]


async def test_edit_decision_rides_the_signal_bus(client_with_mind):
    c, rig = client_with_mind
    # Shaped: `soul.yaml` points at these headings, and a rewrite that drops
    # them is refused before it can be queued (test_selfedit.py).
    persona = ("---\nsoul: persona\nmutable: true\npersonality: \"quiet\"\n"
               "---\n# Persona\n\n## Appearance\n\nv2\n\n## Manner\n\nv2\n"
               "\n## Inner life\n\nHer music.\n\n## Growth\n\nKeep practising.\n")
    edit = rig.mind.selfedit.propose("soul/PERSONA.md", persona, reason="grown")
    assert edit.outcome == "queued"
    r = c.post(f"/api/mind/edits/{edit.id}", json={"approve": True})
    assert r.json()["queued"] is True
    # not applied yet — the loop consumes the decision on its next tick
    assert rig.mind.selfedit.pending()
    await rig.mind.tick()
    assert rig.mind.selfedit.pending() == []
    assert rig.mind.vault.read("soul/PERSONA.md") == persona
    # and the decision itself is journaled
    day_files = list((rig.mind.vault.vault / "memory" / "episodic").glob("*.md"))
    assert any("you applied my edit" in p.read_text() for p in day_files)


async def test_you_can_approve_your_own_version_of_her_edit(client_with_mind):
    """The panel shows what an edit changes, and lets you rewrite it before
    approving: her proposal stays as she wrote it in the queue, your version
    rides the ruling, and the one that lands is yours."""
    c, rig = client_with_mind
    persona = ("---\nsoul: persona\nmutable: true\npersonality: \"quiet\"\n"
               "---\n# Persona\n\n## Appearance\n\nv2\n\n## Manner\n\nv2\n"
               "\n## Inner life\n\nHer music.\n\n## Growth\n\nKeep practising.\n")
    edit = rig.mind.selfedit.propose("soul/PERSONA.md", persona, reason="grown")
    (shown,) = c.get("/api/mind").json()["pending_edits"]
    assert "+v2" in shown["diff"] and shown["content"] == persona

    # a rewrite that drops what soul.yaml points at is refused to you, now
    broken = "---\nsoul: persona\n---\n# Persona\n\nno headings left\n"
    r = c.post(f"/api/mind/edits/{edit.id}", json={"approve": True, "content": broken})
    assert r.status_code == 422
    assert rig.mind.selfedit.pending()[0]["content"] == persona

    mine = persona.replace("## Manner\n\nv2", "## Manner\n\nmine")
    r = c.post(f"/api/mind/edits/{edit.id}", json={"approve": True, "content": mine})
    assert r.json() == {"queued": True, "id": edit.id, "revised": True}
    await rig.mind.tick()
    assert rig.mind.selfedit.pending() == []
    assert rig.mind.vault.read("soul/PERSONA.md") == mine
    day_files = list((rig.mind.vault.vault / "memory" / "episodic").glob("*.md"))
    assert any("in your own words" in p.read_text() for p in day_files)


async def test_a_stale_edit_is_refused_to_you_with_why(client_with_mind):
    """Two patches proposed in a row, each built without the other: once the
    first is approved, the second no longer lands, and approving it as written
    would undo the first. The route says so (409) instead of posting a signal
    the tick would only leave queued; reject and your own version still work."""
    c, rig = client_with_mind
    selfedit = rig.mind.selfedit
    current = selfedit.vault.read("soul/PERSONA.md")
    line = next(x for x in current.splitlines() if x.strip()
                and not x.startswith(("#", "-", "---")) and ":" not in x)

    def patch(replace):
        return selfedit.propose(
            "soul/PERSONA.md", current.replace(line, replace, 1),
            reason=replace, patch={"find": line, "replace": replace})

    first, second = patch("First version."), patch("Second version.")
    assert c.post(f"/api/mind/edits/{first.id}", json={"approve": True}).status_code == 200
    await rig.mind.tick()
    assert "First version." in selfedit.vault.read("soul/PERSONA.md")

    r = c.post(f"/api/mind/edits/{second.id}", json={"approve": True})
    assert r.status_code == 409 and "no longer in it" in r.json()["detail"]
    sigs = [s for s in rig.mind.bus.next(0)[0] if s.type == "selfedit_decision"
            and s.payload.get("id") == second.id]
    assert sigs == [], "refused before anything was posted"
    (shown,) = c.get("/api/mind").json()["pending_edits"]
    assert shown["stale"] and shown["diff"] == [f"-{line}", "+Second version."]
    assert "First version." in shown["draft"]

    mine = shown["draft"].replace("First version.", "Both versions.")
    r = c.post(f"/api/mind/edits/{second.id}", json={"approve": True, "content": mine})
    assert r.status_code == 200 and r.json()["revised"] is True
    await rig.mind.tick()
    assert selfedit.vault.read("soul/PERSONA.md") == mine
    assert selfedit.pending() == []


def test_unknown_edit_is_404(client_with_mind):
    c, _ = client_with_mind
    assert c.post("/api/mind/edits/nope", json={"approve": True}).status_code == 404


# --- the DREAM roster and its trigger (SPEC §21.3) --------------------------
# The one part of the mind surface that *acts* rather than reporting. It runs
# inline, unlike the self-edit decision above, and deliberately: a decision
# belongs to the loop's next tick, but a test you are watching has to answer you.


def test_dream_status_lists_the_night(client_with_mind):
    c, _rig = client_with_mind
    data = c.get("/api/mind/dream").json()
    names = [j["name"] for j in data["jobs"]]
    assert names[0] == "consolidate"                # priority order, as the loop runs it
    assert {"diary", "strategy"} <= set(names)
    assert data["window"] == [2, 6]
    assert all("backlog" in j and "enabled" in j for j in data["jobs"])


async def test_dream_run_answers_with_the_prompts_it_sent(client_with_mind):
    """The whole point of the button: the exact system message, the exact
    input and the raw completion, without waiting until 3am to see them."""
    c, rig = client_with_mind
    day = rig.mind.vault.vault / "memory" / "episodic" / "2026-07-04.md"
    day.parent.mkdir(parents=True, exist_ok=True)
    day.write_text("# Journal — 2026-07-04\n\n### 10:01  user: the rain kept up\n")
    body = c.post("/api/mind/dream/run",
                  json={"job": "diary", "day": "2026-07-04", "dry_run": True}).json()
    assert body["dry_run"] is True
    assert body["writes"] == ["diary/2026-07-04.md"]
    exchange = body["exchanges"][0]
    assert "diary entry" in exchange["system"]
    assert "the rain kept up" in exchange["user"]
    assert exchange["completion"]
    # dry: nothing on disk, nothing marked done
    assert not (rig.mind.vault.vault / "workspace" / "diary").exists()
    assert "2026-07-04" in rig.mind.dreams.backlog()


async def test_a_wet_dream_run_writes_and_journals(client_with_mind):
    c, rig = client_with_mind
    day = rig.mind.vault.vault / "memory" / "episodic" / "2026-07-04.md"
    day.parent.mkdir(parents=True, exist_ok=True)
    day.write_text("# Journal — 2026-07-04\n\n### 10:01  user: the rain kept up\n")
    body = c.post("/api/mind/dream/run", json={"job": "diary", "day": "2026-07-04"}).json()
    assert body["dry_run"] is False
    entry = rig.mind.vault.vault / "workspace" / "diary" / "2026-07-04.md"
    assert entry.is_file()
    day_files = list((rig.mind.vault.vault / "memory" / "episodic").glob("*.md"))
    assert any("wrote a diary entry" in p.read_text() for p in day_files)


def test_running_the_night_does_not_move_the_activity_ladder(client_with_mind):
    """A night you asked for is not evidence she drifted into one — and a DREAM
    state written by a button is a lie the timeline then shows you forever."""
    c, rig = client_with_mind
    before = rig.mind.activity.state
    c.post("/api/mind/dream/run", json={"dry_run": True})
    assert rig.mind.activity.state == before


# ---- the roster a character owns (SPEC §21.2) ------------------------------

def test_the_job_files_are_listed_apart_from_the_roster(client_with_mind):
    """Two different questions. `/dream` is what will run tonight — builtins
    and files folded together. `/dream/jobs` is what is on disk, which is the
    only thing an editor can edit."""
    c, _rig = client_with_mind
    data = c.get("/api/mind/dream/jobs").json()
    names = {job["name"] for job in data["jobs"]}
    assert {"diary", "strategy", "selfie"} <= names
    assert all(job["builtin"] for job in data["jobs"])
    assert set(data["kinds"]) == {"prompt", "research"}
    assert "consolidate" in data["builtins"]


def test_writing_a_job_file_rebuilds_the_running_roster(client_with_mind):
    """The point of the route. An edit that needed a restart to take effect is
    an edit you cannot iterate on, which is the whole complaint the Dreams
    section was built to answer."""
    c, rig = client_with_mind
    before = rig.mind.dreams.get("diary").priority
    body = ("---\nname: diary\ntitle: Diary\npriority: 0.91\n---\n\n"
            "You are {char}. Write one line about the day.\n")
    assert c.put("/api/mind/dream/jobs/diary", json={"text": body}).status_code == 200
    assert before != 0.91
    assert rig.mind.dreams.get("diary").priority == 0.91
    assert rig.mind.dreams.get("diary").prompt_override.endswith("about the day.")
    # …and the roster is still sorted, so the new priority actually reorders it
    priorities = [job.priority for job in rig.mind.dreams.jobs]
    assert priorities == sorted(priorities, reverse=True)


def test_a_new_research_job_arrives_as_one(client_with_mind):
    c, rig = client_with_mind
    body = ("---\nname: market-brief\ntitle: Brief\nkind: research\n"
            "topics: [\"semis\"]\n---\n\nYou are {char}. Write it up.\n")
    assert c.put("/api/mind/dream/jobs/market-brief",
                 json={"text": body}).status_code == 200
    job = rig.mind.dreams.get("market-brief")
    assert job is not None and job.kind == "research"
    assert job.standing is True          # the default for the kind


def test_deleting_a_builtins_file_reverts_it_to_the_shipped_prompt(client_with_mind):
    c, rig = client_with_mind
    c.put("/api/mind/dream/jobs/diary",
          json={"text": "---\nname: diary\n---\n\nSomething else entirely.\n"})
    assert rig.mind.dreams.get("diary").prompt_override == "Something else entirely."
    out = c.delete("/api/mind/dream/jobs/diary")
    assert out.status_code == 200 and out.json()["reverted"] is True
    assert rig.mind.dreams.get("diary").prompt_override == ""


def test_a_job_name_that_is_a_path_never_becomes_one(client_with_mind, seeded_vault):
    """The one place a name turns into a path.

    Two layers refuse these and the test does not care which: a `%2F` never
    reaches the handler at all, because the router resolves the escaped path
    first and finds no route; the rest are refused by `JOB_NAME_RE` with a
    sentence saying what a name looks like. What matters is that no spelling of
    a name reaches outside `vault/dreams/`.
    """
    c, _rig = client_with_mind
    for bad in ("..%2F..%2Fsoul%2FPERSONA", "Diary", ".hidden", "a b"):
        r = c.put(f"/api/mind/dream/jobs/{bad}",
                  json={"text": "---\nname: x\n---\n\nbody\n"})
        assert r.status_code >= 400, bad
    assert (seeded_vault / "soul" / "PERSONA.md").read_text()   # untouched
    assert sorted(p.name for p in (seeded_vault / "dreams").iterdir()) == [
        "README.md", "diary.md", "inquiry.md", "selfie.md", "strategy.md"]


def test_a_file_that_would_not_work_is_refused_with_the_shape_that_would(client_with_mind):
    """§34.2: a refusal has to teach. 'invalid' sends you nowhere."""
    c, _rig = client_with_mind
    r = c.put("/api/mind/dream/jobs/notes", json={"text": "just some prose"})
    assert r.status_code == 422
    assert "frontmatter" in r.json()["detail"]
    r = c.put("/api/mind/dream/jobs/notes",
              json={"text": "---\nname: other\n---\n\nbody\n"})
    assert r.status_code == 422 and "have to agree" in r.json()["detail"]


def test_an_unknown_dream_job_is_404(client_with_mind):
    c, _rig = client_with_mind
    r = c.post("/api/mind/dream/run", json={"job": "nonesuch"})
    assert r.status_code == 404


def test_manual_dream_validates_day_and_clamps_budget(client_with_mind, monkeypatch):
    c, rig = client_with_mind
    received = []
    original = rig.mind.dream_now

    async def capture(**kwargs):
        received.append(kwargs)
        return await original(**kwargs)

    monkeypatch.setattr(rig.mind, "dream_now", capture)
    assert c.post("/api/mind/dream/run", json={
        "dry_run": True, "budget": 10 ** 9}).status_code == 200
    assert received[-1]["token_budget"] == rig.mind.cfg.mind_dream_tick_tokens
    assert c.post("/api/mind/dream/run", json={
        "dry_run": True, "budget": -10}).status_code == 200
    assert received[-1]["token_budget"] == 1
    for payload in ({"day": "../USER"}, {"day": "2026-02-30"},
                    {"budget": "many"}, {"budget": True}):
        assert c.post("/api/mind/dream/run", json=payload).status_code == 422


def test_manual_dream_maps_inference_capacity_to_503(client_with_mind, monkeypatch):
    from yurios.app.providers.admission import InferenceBusy

    c, rig = client_with_mind

    async def busy(**_kwargs):
        raise InferenceBusy("full")

    monkeypatch.setattr(rig.mind, "dream_now", busy)
    response = c.post("/api/mind/dream/run", json={"dry_run": True})
    assert response.status_code == 503
    assert response.headers["retry-after"] == "1"


def test_start_async_builds_the_mind_over_the_real_brain(cfg, seeded_vault):
    """The `python -m yurios.world` path: create_app with the real brain
    (fake models) boots the mind on the server's event loop (SPEC §15)."""
    from .conftest import CannedChat, FakeEmbedder, FakeUtility
    app_cfg = cfg.model_copy(update={
        "tools_backend": "off", "vault_dir": seeded_vault,
        "embed_dim": FakeEmbedder.dim,
        "corpus_dir": seeded_vault.parent / "corpus",
        "trace_dir": seeded_vault.parent / "traces"})
    app = create_app(app_cfg, chat_model=CannedChat(),
                     utility_model=FakeUtility(), embedder=FakeEmbedder())
    with TestClient(app) as c:
        health = c.get("/api/health").json()
        assert health["mind"] == "running"
        assert health["activity"] in ("ENGAGED", "IDLE", "DORMANT", "DREAM")
        assert c.get("/api/mind").status_code == 200
        boot = c.get("/api/boot").json()
        states = {s["key"]: s["state"] for s in boot["services"]}
        assert states["mind"] == "ready"
        # the situation seam swapped: the brain's prompts now carry the store's
        # stage (presence line included), not just the host rendering
        rt = c.app.state.rt
        assert rt.brain.world is rt.mind.world


def test_the_budget_resets_through_the_running_governor(client_with_mind):
    c, rig = client_with_mind
    rig.mind.budget.debit("a" * 4000)
    body = c.post("/api/mind/budget/reset").json()
    assert body["spent_tokens"] == 0 and body["reset_from"] == 1000
    assert c.get("/api/mind").json()["budget"]["spent_tokens"] == 0


def test_mindless_app_reports_503(cfg):
    app = create_app(cfg.model_copy(update={"tools_backend": "off",
                                            "mind_enabled": False}),
                     brain=FakeBrain())
    with TestClient(app) as c:
        assert c.get("/api/mind").status_code == 503
        assert c.post("/api/mind/research", files={
            "file": ("a.md", b"words", "text/markdown")}).status_code == 503
        # The desk still takes it — her hands can reach it if you mention it —
        # but there is no mind to tell, and the answer says so.
        handed = c.post("/api/mind/workspace/inbox", files={
            "file": ("a.md", b"words", "text/markdown")}).json()
        assert handed["noticed"] is False and handed["wakes"] is False
        health = c.get("/api/health").json()
        assert health["mind"] == "disabled"            # the truth, not a guess
        assert health["tool_count"] == 0                # no hands were configured


# ---------------------------------------------- /api/mind/reading (SPEC §24.3)
#
# The panel behind the inner-life tab's reading block: what she is reading, what
# it will cost in model calls, and the two buttons that stop it without losing
# the document.

def test_reading_answers_even_when_she_is_reading_nothing(client_with_mind):
    """A panel that 503s tells you nothing about whether anything is happening."""
    c, _rig = client_with_mind
    body = c.get("/api/mind/reading").json()
    assert body["mind"] is True
    assert body["reading"] is None
    assert body["runs"] == [] and body["held"] == []


def test_reading_shows_what_is_held_and_what_finishing_it_costs(client_with_mind):
    c, rig = client_with_mind
    # A book, not a web page: a held source is kept rather than read, and
    # finishing it costs nothing (SPEC §20.1).
    doc = rig.mind.knowledge.park("a-long-book.md",
                                  text="A paragraph.\n\n" * 400)
    (held,) = c.get("/api/mind/reading").json()["held"]
    assert held["doc"] == doc and held["done"] == 0
    assert held["passages"] > 1 and held["remaining_calls"] >= held["passages"]
    assert "stopped it" in held["reason"]


def test_resuming_a_held_doc_puts_it_back_in_her_way(client_with_mind):
    c, rig = client_with_mind
    doc = rig.mind.knowledge.park("web-a-long-page.md",
                                  text="A paragraph.\n\n" * 400)
    assert rig.mind.knowledge.pending_docs() == []

    assert c.post("/api/mind/reading/resume", json={"doc": doc}).status_code == 200
    assert rig.mind.knowledge.pending_docs() == [doc], "the tick can have it now"
    assert c.get("/api/mind/reading").json()["held"] == []


def test_resuming_something_she_never_stopped_is_a_404(client_with_mind):
    c, _rig = client_with_mind
    assert c.post("/api/mind/reading/resume",
                  json={"doc": "nothing.md"}).status_code == 404


def test_stopping_when_she_is_not_reading_says_so(client_with_mind):
    c, _rig = client_with_mind
    assert c.post("/api/mind/reading/stop", json={}).status_code == 409
    assert c.post("/api/mind/reading/stop",
                  json={"run": "nope"}).status_code == 404


async def test_stopping_a_live_run_through_the_route(client_with_mind, clock):
    """The button, end to end: the route reaches the runner the tool loop uses,
    and the run winds down through its own ending rather than being killed."""
    from yurios.world.research import Researcher
    from yurios.world.tools.fetch import FakeFetcher
    from yurios.world.tools.search import FakeSearch

    c, rig = client_with_mind
    r = Researcher(FakeSearch(), FakeFetcher(), clock=clock,
                   post=lambda *a, **k: {}, speak=None,
                   knowledge=lambda: rig.mind.knowledge)
    c.app.state.rt.research = r
    r.start({"id": "r1", "topic": "tea", "depth": 2})

    body = c.get("/api/mind/reading").json()
    assert [run["stage"] for run in body["runs"]] == ["searching"]

    assert c.post("/api/mind/reading/stop", json={"run": "r1"}).json()["stopped"]
    assert r.runs()[0]["stage"] == "stopping"
    assert c.post("/api/mind/reading/stop", json={"run": "r1"}).status_code == 200


async def test_watching_a_long_read_and_stopping_it_from_the_panel(
        client_with_mind):
    """The whole feature in one test: a document long enough to watch, the
    numbers the panel shows while it is being read, the stop button, and the
    guarantee that what's left is not read again until you resume it."""
    import asyncio

    c, rig = client_with_mind
    store = rig.mind.knowledge
    real = store._contextualize

    async def unhurried(doc, chunk):          # a local model is not instant
        await asyncio.sleep(0.02)
        return await real(doc, chunk)

    store._contextualize = unhurried
    store.vault.write("knowledge/reference/long.md", "A paragraph.\n\n" * 600)

    task = asyncio.create_task(store.ingest("long.md"))
    live = None
    try:
        for _ in range(200):                  # wait for the read to be visible
            await asyncio.sleep(0.02)
            live = c.get("/api/mind/reading").json()["reading"]
            if live and live["done"] >= 2:
                break
        assert live and live["doc"] == "long.md"
        assert 0 < live["done"] < live["passages"]
        assert live["calls"] == live["passages"] * live["calls_each"]
        assert live["calls_done"] == live["done"] * live["calls_each"]

        assert live["stopping"] is False
        assert c.post("/api/mind/reading/stop", json={}).json()["stopped"]
        # the gap the panel's "busy pausing" button lives in: asked for, and
        # still reading, until the passage in flight is finished and paid for
        asked = c.get("/api/mind/reading").json()["reading"]
        assert asked is None or asked["stopping"] is True
        result = await asyncio.wait_for(task, timeout=10)
    finally:
        task.cancel()

    assert result.held and 0 < result.chunks < live["passages"]
    body = c.get("/api/mind/reading").json()
    assert body["reading"] is None
    (held,) = body["held"]
    assert held["doc"] == "long.md" and held["done"] == result.chunks
    assert store.pending_docs() == [], "held is held: no tick will touch it"

    # …and it is exactly as resumable as the panel's button claims
    assert c.post("/api/mind/reading/resume", json={"doc": "long.md"}).is_success
    assert store.pending_docs() == ["long.md"]
    assert store._resume_point("long.md") == result.chunks


# --- goals of her own: the two controls beside them (SPEC §22.1) ------------

async def test_letting_go_of_a_goal_goes_through_the_mind(client_with_mind):
    """Like a self-edit ruling and unlike the switch below: a decision about a
    particular goal is a signal, so the loop applies it and journals it."""
    c, rig = client_with_mind
    goal = rig.mind.goals.add("something I have gone off", kind="task")

    r = c.post(f"/api/mind/goals/{goal.id}/abandon")
    assert r.json()["queued"] is True
    assert c.post(f"/api/mind/goals/{goal.id}/abandon").json()["queued"] is True
    assert rig.mind.goals.get(goal.id).state != "abandoned"   # not yet

    await rig.mind.tick()
    assert rig.mind.goals.get(goal.id).state == "abandoned"
    day_files = list((rig.mind.vault.vault / "memory" / "episodic").glob("*.md"))
    assert sum(p.read_text().count("you let go of") for p in day_files) == 1


async def test_letting_go_of_a_goal_hands_its_undelivered_photo_on(
        client_with_mind):
    """The control abandons the work, not a picture already made for them."""
    c, rig = client_with_mind
    shot = "/selfies/finished-but-unseen.png"
    goal = rig.mind.goals.add(
        "finish the picture", kind="task", provenance="user:chat",
        meta={"product": {"image_url": shot, "selfie_id": "unseen",
                          "deliver": "vault"}})

    assert c.post(f"/api/mind/goals/{goal.id}/abandon").is_success
    await rig.mind.tick()

    assert rig.mind.goals.get(goal.id).state == "abandoned"
    heir = next(g for g in rig.mind.goals.all()
                if g.provenance == f"followup:{goal.id}")
    assert heir.kind == "reach_out"
    assert heir.product["image_url"] == shot


def test_a_goal_that_is_already_gone_is_404(client_with_mind):
    c, rig = client_with_mind
    goal = rig.mind.goals.add("done and dusted", kind="task")
    rig.mind.goals.set_state(goal.id, "done")
    assert c.post(f"/api/mind/goals/{goal.id}/abandon").status_code == 404
    assert c.post("/api/mind/goals/nope/abandon").status_code == 404


def test_the_filing_switch_lands_at_once_and_shows_in_the_snapshot(
        client_with_mind):
    """A permission, not a decision she gets a say in — so it applies straight
    to the running mind rather than waiting for a tick."""
    c, rig = client_with_mind
    assert c.get("/api/mind").json()["goal_filing"]["enabled"] is True

    assert c.post("/api/mind/goals/filing",
                  json={"enabled": False}).json()["enabled"] is False
    assert rig.mind.cfg.mind_goal_filing_enabled is False
    assert c.get("/api/mind").json()["goal_filing"]["enabled"] is False

    c.post("/api/mind/goals/filing", json={"enabled": True})
    assert rig.mind.cfg.mind_goal_filing_enabled is True


def test_the_snapshot_counts_only_her_goals_against_the_cap(client_with_mind):
    c, rig = client_with_mind
    rig.mind.goals.add("something you asked for", provenance="user:remind-me")
    rig.mind.goals.add("something she wanted", provenance="strategy:2026-07-06")
    filing = c.get("/api/mind").json()["goal_filing"]
    assert filing["open"] == 1 and filing["max"] > 0


def test_workspace_save_requires_the_version_opened_by_the_editor(client_with_mind):
    c, rig = client_with_mind
    url = "/api/mind/workspace/file"
    rig.mind.workspace.write("draft.md", "original")
    first = c.get(url, params={"path": "draft.md"}).json()
    assert c.put(url, json={**first, "text": "new"}).status_code == 200
    assert c.put(url, json={**first, "text": "stale"}).status_code == 409
    assert rig.mind.workspace.read("draft.md") == "new\n"
