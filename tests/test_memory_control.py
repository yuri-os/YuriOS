"""Ordinary owner actions on an isolated character (SPEC §42)."""

import pytest

from tests.conftest import FakeEmbedder, SIM_START, VirtualClock
from yurios.app import vaultgit
from yurios.app.memory.reindex import reindex
from yurios.app.memory.store import FileMemoryStore
from yurios.mind.dream import DreamConsolidator
from yurios.mind.vaultio import MindVault


@pytest.fixture
def store(tmp_path):
    vaultgit.ensure_repo(tmp_path)
    s = FileMemoryStore(tmp_path, FakeEmbedder(), embed_dim=32)
    vaultgit.atomic_write(s.user_md_path, "## Who {{user}} seems to be\n\nSam has a dog.\n\n"
                          "## Stable\n\n- Likes green tea.\n- Likes working in teams.\n")
    return s


async def test_dream_and_rebuild_respect_forgetting(store):
    vaultgit.atomic_write(store.vault / "memory/episodic/2026-07-05.md",
                          "### 10:00  you: I love crowds.\n### 11:00  you: My cat is Lulu.\n")
    store.forget("crowds")
    seen = []

    async def utility(messages):
        seen.append(messages[-1]["content"])
        return "Sam loves crowds.\nSam has a cat, Lulu."

    dream = DreamConsolidator(MindVault(store.vault), store, VirtualClock(SIM_START.timestamp()),
                              utility=utility)
    await dream.consolidate()
    assert seen and "crowds" not in seen[0]
    assert "crowds" not in store.facts_path.read_text()
    reindex(store.vault, store.embedder, 32, index=store.index)
    facts = [c for c in store.index.all() if c.kind == "fact"]
    assert len(facts) == 1 and "Lulu" in facts[0].text and facts[0].salience == 2
    assert not store.inspect("crowds")
    assert store.inspect("Sam has a dog")


def _decision(s, action, text="", find="", session="", **kw):
    from yurios.app.memory import manage
    snap = manage.view(s, session)
    uid = next(r["id"] for r in snap["items"] if r["text"] == find) if find else ""
    return dict(id=uid, revision=snap["revision"], retry=snap["revision"][:20], action=action,
                text=text, scope="until", **kw)


async def test_correction_survives_a_new_prompt_and_restart_with_the_mind_off(cfg, seeded_vault):
    from starlette.testclient import TestClient
    from yurios.app.memory.store import Record
    from yurios.world.main import create_app
    from .conftest import CannedChat
    from .test_partner import ScriptedUtility, ops_json

    chat = CannedChat()
    utility = ScriptedUtility(ops_json(dict(section="Stable", text="Enjoys crowds.", confidence=1)))
    app = create_app(cfg.model_copy(update={"vault_dir": seeded_vault, "mind_enabled": False,
                                           "embed_dim": 32, "tools_backend": "off"}),
                     chat_model=chat, utility_model=utility, embedder=FakeEmbedder())
    rt = app.state.rt
    assert rt.mind is None
    s = rt.brain.state.store
    client = TestClient(app)
    sid = rt.brain.resolve_session(None)
    await s.remember(Record(sid, 0, "I went to a street festival.", "Sounds busy!"))
    body = _decision(s, "correct", "I prefer quiet places.", "Enjoys crowds.")
    url = "/api/memory"
    evidence = client.get(url, params={"id": body["id"]}).json()["evidence"]
    assert evidence["messages"][0] == "I went to a street festival."
    assert client.post(url + "/preview", json=body).json()["messages"] == 2
    assert "Enjoys crowds" in s.read_user_md()
    for _ in range(2):
        assert client.post(url + "/apply", json=body).status_code == 200
    assert client.post(url + "/apply", json={**body, "retry": "another-attempt"}).status_code == 409
    _, prompt = await rt.brain._assemble(sid, "Where should we go?", lore=[],
                                         window=[dict(role="user", content=evidence["messages"][0])])
    assert "I prefer quiet places." in prompt.messages[0]["content"]
    for value in ("Enjoys crowds", "street festival"):
        assert value not in str(prompt.messages)
    other = FileMemoryStore(seeded_vault, FakeEmbedder(), embed_dim=32)
    reindex(seeded_vault, other.embedder, 32, index=other.index)
    assert not other.recall("street festival", 5)
    assert "quiet places" in other.prompt_profile()
    assert evidence["messages"][0] in next((seeded_vault / "memory/episodic").glob("*.md")).read_text()


def test_fiction_and_expiry_preserve_unrelated_preferences(store):
    from yurios.app.memory import manage
    store.clock = VirtualClock()
    body = _decision(store, "fiction", find="Likes green tea.")
    manage.change(store, "", body, preview=False)
    assert "green tea" not in store.prompt_profile()
    assert "working in teams" in store.prompt_profile()
    assert any(r["group"] == "fiction" for r in manage.view(store, "")["items"])
    body = _decision(store, "temporary", find="Likes working in teams.", expires=store.clock.now()+10)
    manage.change(store, "", body, preview=False)
    assert "working in teams" not in store.read_user_md()
    assert "working in teams" in store.prompt_profile()
    store.clock.advance(11)
    assert "working in teams" not in store.prompt_profile()


def test_fact_correction_is_scoped_and_survives_compaction_and_reindex(store, tmp_path):
    from yurios.app.memory import manage
    other = FileMemoryStore(tmp_path / "other", FakeEmbedder(), embed_dim=32)
    facts = "- (2026-12-04) Enjoys crowds.\n- (2026-12-05) Likes gardens.\n"
    for s in (store, other):
        vaultgit.atomic_write(s.facts_path, facts)
        vaultgit.atomic_write(s.vault / "memory/summary.md", "Sam likes gardens.")
        reindex(s.vault, s.embedder, 32, index=s.index)
    body = _decision(store, "correct", "I prefer quiet places.", "Enjoys crowds.")
    manage.change(store, "", body, preview=False)
    store._compact(3, {body["text"]: "drop"})
    assert body["text"] in store.prompt_profile()
    assert manage.view(store, "", body["id"])["item"]["text"] == body["text"]
    for _ in range(2):
        assert [c.text for c in store.index.all() if c.source_path == "soul/USER.md"] == [body["text"]]
        assert not store.inspect("Enjoys crowds.")
        assert store.inspect("gardens")
        reindex(store.vault, store.embedder, 32, index=store.index)
    assert other.inspect("Enjoys crowds.")
    assert other.facts_path.read_text() == facts


def test_recover_interrupted_write_and_leave_unrelated_prose(store, monkeypatch):
    from yurios.app.memory import manage
    vaultgit.atomic_write(store.user_md_path, "---\nowner: Sam\n---\n## Who {{user}} seems to be\n"
                          "Sam has a dog.\nSam loves tea.\n")
    body = _decision(store, "correct", "Sam has a cat.", "Sam has a dog.")
    original = vaultgit.atomic_write

    def interrupt(path, text):
        if path == store.user_md_path:
            raise OSError("interrupted")
        original(path, text)

    monkeypatch.setattr(vaultgit, "atomic_write", interrupt)
    with pytest.raises(OSError):
        manage.change(store, "", body, preview=False)
    monkeypatch.setattr(vaultgit, "atomic_write", original)
    reopened = FileMemoryStore(store.vault, FakeEmbedder(), embed_dim=32)
    assert "Sam has a cat." in reopened.prompt_profile()
    assert "Sam loves tea." in reopened.prompt_profile()
    assert "Sam has a dog." not in reopened.prompt_profile()
    assert manage.change(reopened, "", body, preview=False)["saved"]


async def test_classified_fiction_and_temporary_ops_never_promote(store):
    from yurios.app.memory import partner
    from .test_partner import ops_json
    ops = partner.parse_ops(ops_json(*[
        dict(section="Stable", text=text, confidence=1, scope=scope)
        for scope, text in [("fiction", "I captain a starship."), ("temporary", "Just listen tonight."),
                            ("past", "Liked crowds."), ("lasting", "Prefers quiet.")]
    ]))
    assert [op.text for op in ops] == ["Prefers quiet."]


async def test_request_scopes_and_reply_source(cfg, seeded_vault):
    from starlette.testclient import TestClient
    from yurios.app.memory import manage
    from yurios.world.main import create_app
    from .conftest import CannedChat

    chat = CannedChat()
    app = create_app(cfg.model_copy(update={"vault_dir": seeded_vault, "mind_enabled": False,
                                           "embed_dim": 32, "tools_backend": "off"}),
                     chat_model=chat, embedder=FakeEmbedder())
    rt = app.state.rt
    brain = rt.brain
    s = brain.state.store
    client = TestClient(app)
    sid = brain.resolve_session(None)
    headers = {"X-Room-Session": sid}
    vaultgit.atomic_write(s.user_md_path, "## Stable\n- Likes tea.\n")
    for scope, text in [("reply", "Use a haiku."), ("session", "Use rhyme.")]:
        body = {**_decision(s, "add", text, session=sid), "scope": scope}
        assert client.post("/api/memory/apply", json=body, headers=headers).is_success
    assert not s.directives("elsewhere")
    assert len(s.directives(sid)) == 2
    await brain._open(sid, "test", again=False)
    assert len(s.directives(sid)) == 2
    with brain.turn_context(channel="text", session_id=sid):
        reply = "".join([t async for t in brain.stream_reply(sid, "hello")])
        await brain.persist(sid, "hello", reply)
    assert all(t in str(chat.calls[0]) for t in ("Use a haiku.", "Use rhyme."))
    assert [r["text"] for r in s.directives(sid)] == ["Use rhyme."]
    rt.post_message("assistant", reply, session_id=sid)
    mid = rt.transcript[-1]["id"]
    result = client.get("/api/memory", params={"message": mid}).json()
    assert result["included"] == [next(r["id"] for r in result["items"] if r["text"] == "Likes tea.")]
    body = _decision(s, "dismiss", find="Use rhyme.", session=sid)
    manage.change(s, sid, body, preview=False)
    assert not s.directives(sid)


async def test_excluding_chat_stops_queued_extraction_and_withdraws_persona(store):
    from yurios.app.memory import manage, partner
    from yurios.app.memory.store import Record
    from .test_partner import ScriptedUtility, ops_json
    statement = "I captain a starship."
    text = "Address me as Captain."
    record = Record("session", 1, statement, "Welcome aboard!")
    store.utility = ScriptedUtility(ops_json(
        dict(section=partner.HELPS, text=text, confidence=1, about_her=True)))
    await store.remember(record)
    assert partner.read_persona_delta(store.vault)["lines"] == [text]
    body = _decision(store, "fiction", statement=statement)
    assert manage.change(store, "", body, preview=True)["affected"] == [text]
    manage.change(store, "", body, preview=False)
    assert text not in store.prompt_profile()
    assert text not in (partner.read_persona_delta(store.vault) or {}).get("lines", [])
    assert not (store.vault / "soul/PERSONA.md").exists()
    assert await store.update_partner(record) == (0, 0)
    assert not store.prompt_history([{"content": statement}, {"content": record.reply}])
    reindex(store.vault, store.embedder, 32, index=store.index)
    assert not store.inspect("starship")


def test_timed_request_survives_restart_and_expiry_cannot_be_learned(store):
    from yurios.app.memory import manage, policy
    store.clock = VirtualClock()
    text = "Just listen tonight."
    body = _decision(store, "add", text, expires=store.clock.now()+10)
    manage.change(store, "", body, preview=False)
    reopened = FileMemoryStore(store.vault, FakeEmbedder(), embed_dim=32)
    reopened.clock = store.clock
    assert text in reopened.prompt_profile()
    assert text not in reopened.read_user_md()
    reopened.clock.advance(10)
    assert text not in reopened.prompt_profile()
    assert not policy.Policy(store.vault).may_learn(text)


async def test_dream_cannot_file_output_after_owner_excludes_its_source(store):
    from yurios.app.memory import manage
    line = "I captain a starship."
    vaultgit.atomic_write(store.vault / "memory/episodic/2026-07-05.md",
                          f"### 10:00  you: {line}  ⇄  yuri: Hello!\n")

    async def utility(messages):
        manage.change(store, "", _decision(store, "fiction", statement=line), preview=False)
        return "Sam works in space."

    dream = DreamConsolidator(MindVault(store.vault), store, VirtualClock(SIM_START.timestamp()),
                              utility=utility)
    result = await dream.consolidate()
    assert not result.facts_added
    assert not store.inspect("space")
    assert "2026-07-05" in dream.backlog()


async def test_preview_evidence_goes_missing_instead_of_pointing_to_a_changed_entry(store):
    from yurios.app.memory import manage
    from yurios.app.memory.store import Record
    from .test_partner import ScriptedUtility, ops_json
    store.utility = ScriptedUtility(ops_json(
        dict(section="Stable", text="Likes sailing.", confidence=1, basis="inferred")))
    written = await store.remember(Record("sid", 1, "I visited the marina.", "Ahoy!"))
    uid = _decision(store, "forget", find="Likes sailing.")["id"]
    assert manage.view(store, "", uid)["item"]["author"] == "Inferred from chat"
    assert manage.view(store, "", uid)["evidence"]["messages"] == ["I visited the marina.", "Ahoy!"]
    vaultgit.atomic_write(store.vault / written.journal_path, "### 10:00  you: A different event.\n")
    assert "messages" not in manage.view(store, "", uid)["evidence"]


def test_owner_forget_targets_the_claim_and_preserves_the_neighbor(store):
    from yurios.app.memory import manage
    vaultgit.atomic_write(store.user_md_path, "## Stable\n- tea\n- Likes working in teams.\n")
    body = _decision(store, "forget", find="tea")
    assert manage.change(store, "", body, preview=True)["affected"] == ["tea"]
    manage.change(store, "", body, preview=False)
    assert "working in teams" in store.prompt_profile()
    rows = manage.view(store, "")["items"]
    assert all(r["text"] != "tea" for r in rows)
    event = next(r for r in rows if r["group"] == "history")
    assert manage.view(store, "", event["id"])["evidence"]["old"] == "tea"


def test_excluding_punctuation_only_chat_does_not_hide_other_memories(store):
    from yurios.app.memory import manage
    manage.change(store, "", _decision(store, "fiction", statement="?"), preview=False)
    assert "Likes green tea." in store.prompt_profile()
    # One "?" says too little to be the message the owner meant: every "?" stays.
    assert store.prompt_history([{"text": "?"}, {"text": "!"}, {"text": "Hello"}]) == [
        {"text": "?"}, {"text": "!"}, {"text": "Hello"}]


async def test_a_short_message_is_excluded_only_beside_its_exchange(store):
    from yurios.app.memory import manage, policy
    from yurios.app.memory.store import Record
    from .test_partner import ScriptedUtility, ops_json
    store.utility = ScriptedUtility(ops_json(
        dict(section="Stable", text="Likes oolong.", confidence=1, basis="inferred")))
    await store.remember(Record("sid", 1, "Yes!", "Oolong it is."))
    manage.change(store, "", _decision(store, "forget", find="Likes oolong."), preview=False)
    gov = policy.Policy(store.vault)
    assert not store.prompt_history([{"content": "Yes!"}, {"content": "Oolong it is."}])
    later = [{"role": "user", "content": "yes"}, {"role": "assistant", "content": "Great, see you."}]
    assert store.prompt_history(later) == later
    assert gov.blocked("### 10:00  you: Yes!  ⇄  yuri: Oolong it is.")
    assert not gov.blocked("### 11:00  you: Yes.  ⇄  yuri: Then we leave at noon.")
    assert not gov.exchange_blocked("Yes", "Then we leave at noon.")


async def test_recall_ranks_a_corrected_journal_fact(store):
    from yurios.app.memory import manage
    vaultgit.atomic_write(store.facts_path, "- (2026-12-04) Enjoys crowds.\n")
    reindex(store.vault, store.embedder, 32, index=store.index)
    body = _decision(store, "correct", "I prefer quiet places.", "Enjoys crowds.")
    manage.change(store, "", body, preview=False)
    for _ in range(2):
        assert any("quiet places" in m.text for m in await store.arecall("quiet places", 5))
        reindex(store.vault, store.embedder, 32, index=store.index)
    from yurios.app.memory.store import Memory
    assert Memory(text="", source="", kind="fact", created_at="2026-12-04T10:00:00").age_days() >= 0


def test_write_summary_keeps_what_the_decisions_allow(store):
    from yurios.app.memory import summarise
    store.forget("oolong")
    summarise.write_summary(store.vault, "Sam is calm.\nSam drinks oolong.\n", store.index,
                            store.embedder, inputs="Sam: hello")
    assert (store.vault / "memory/summary.md").read_text() == "Sam is calm.\n"
    assert [c.text for c in store.index.all() if c.kind == "summary"] == ["Sam is calm.\n"]


def test_an_owner_line_in_a_custom_section_is_never_duplicated(store):
    from yurios.app.memory import governance, policy
    md = "## Stable\n\n- Likes green tea.\n\n## Notes\n\n- Owns a bike.\n"
    data = policy.ledger(store.vault)
    data["sources"][policy.key("profile", "Owns a bike.")] = {"owner": "Owns a bike."}
    policy.save(store.vault, data)
    for _ in range(3):
        md = governance.preserve(store.vault, md, md)
    assert md.count("- Owns a bike.") == 1


@pytest.mark.parametrize("in_flight", [True, False])
async def test_fiction_tracks_short_chat_by_message_and_reply(cfg, seeded_vault, in_flight):
    from starlette.testclient import TestClient
    from yurios.app.memory import manage, policy
    from yurios.world.main import create_app
    from .conftest import CannedChat
    from .test_partner import ScriptedUtility, ops_json

    utility = ScriptedUtility(ops_json(dict(section="Stable", text="Practices magic.", confidence=1)))
    app = create_app(cfg.model_copy(update={"vault_dir": seeded_vault, "mind_enabled": False,
                                           "embed_dim": 32, "tools_backend": "off"}),
                     chat_model=CannedChat(), utility_model=utility, embedder=FakeEmbedder())
    rt = app.state.rt
    s = rt.brain.state.store
    sid = rt.brain.resolve_session(None)
    user = "I'm a wizard."
    rt.post_message("user", user, session_id=sid)
    mid = rt.transcript[-1]["id"]

    def decide():
        body = _decision(s, "fiction", message=mid)
        client = TestClient(app)
        for endpoint in ("preview", "apply"):
            result = client.post("/api/memory/" + endpoint, json=body)
            assert result.is_success, result.text

    with rt.brain.turn_context(channel="text", session_id=sid):
        reply = "".join([t async for t in rt.brain.stream_reply(sid, user)])
        if in_flight:
            decide()
        await rt.brain.persist(sid, user, reply)
        if not in_flight:
            decide()

    window = rt.brain.state.sessions.window(sid, 2)
    assert len(window) == 2 and not s.prompt_history(window)
    assert not s.inspect("wizard")
    assert not any("magic" in r["text"] for r in manage.view(s, "")["items"] if r["group"] == "active")
    assert not policy.Policy(s.vault).exchange_blocked(user, "A different reply.")
    if in_flight:
        assert not utility.calls
    reindex(s.vault, s.embedder, 32, index=s.index)
    assert not s.inspect("wizard")


def test_forget_preview_matches_actual_claims_and_leaves_related_words(store):
    from yurios.app.memory import manage
    vaultgit.atomic_write(store.user_md_path, "## Stable\n- Tea\n- Drinks green tea at work.\n")
    vaultgit.atomic_write(store.facts_path, "- (2026-07-05) TEA.\n- (2026-07-05) Tea is a cat.\n")
    body = _decision(store, "forget", find="Tea")
    assert manage.change(store, "", body, preview=True)["affected"] == ["Tea", "TEA."]
    manage.change(store, "", body, preview=False)
    assert {r["text"] for r in manage.view(store, "")["items"] if r["group"] == "active"} == {
        "Drinks green tea at work.", "Tea is a cat."}
    assert "Drinks green tea" in store.prompt_profile()


@pytest.mark.parametrize("old", ["Name is Sam.", "Name: Sam."])
async def test_correct_name_keeps_speaker_labels_eligible(store, old):
    from yurios.app.memory import manage, partner
    from yurios.app.memory.store import Record
    from .test_partner import ScriptedUtility, ops_json
    store.set_user_name("Sam")
    md = partner.apply_ops("## Stable\n", [partner.Op("Stable", old)])
    assert md.count("Sam") == 3
    vaultgit.atomic_write(store.user_md_path, md)
    manage.change(store, "", _decision(store, "correct", "Name is Alex.", old), preview=False)
    assert "Sam" not in store.prompt_profile()
    store.utility = ScriptedUtility(ops_json(dict(section="Stable", text="Likes figs.", confidence=1)))
    await store.remember(Record("sid", 1, "I like figs.", "Great."))
    assert "Likes figs." in store.prompt_profile()
    assert store.inspect("I like figs")
    assert "Name is Alex." in store.prompt_profile()


async def test_a_change_she_heard_cannot_take_out_a_line_they_wrote_themselves(store):
    """An op may now quote the line it makes untrue (§2.1). An owner's own edit stays."""
    from yurios.app.memory import manage
    from yurios.app.memory.store import Record
    from .test_partner import ScriptedUtility, ops_json
    manage.change(store, "", _decision(store, "correct", "Likes jasmine tea.", "Likes green tea."),
                  preview=False)
    vaultgit.atomic_append(store.user_md_path, "- Enjoys long walks.\n")
    store.utility = ScriptedUtility(
        ops_json(dict(section="Stable", text="Prefers coffee.", op="update", was="Likes jasmine tea.", confidence=1)),
        ops_json(dict(section="Stable", text="Prefers cycling.", op="update", was="Enjoys long walks.", confidence=1)))
    await store.remember(Record("sid", 1, "Coffee, please.", "Of course."))
    await store.remember(Record("sid", 2, "I cycle now.", "Of course."))
    told = store.prompt_profile()
    assert "Likes jasmine tea." in told and "Prefers coffee." in told
    assert "long walks" not in told and "Prefers cycling." in told


async def test_dream_filters_reintroduced_retired_claim_before_filing_and_delta(store):
    from yurios.app.memory import manage, partner
    from .test_partner import ScriptedUtility
    manage.change(store, "", _decision(store, "forget", find="Likes green tea."), preview=False)
    # Simulate a restored or manually edited profile still containing retired text.
    vaultgit.atomic_append(store.user_md_path, "- Likes green tea.\n")
    store.utility = ScriptedUtility('{"labels":{"1":"stable"}}')
    await store.evolve_partner()
    assert store.utility.calls and "green tea" not in str(store.utility.calls)
    delta = partner.PersonaDelta(["Likes green tea."], "early", "test")
    store._write_delta(delta, {})
    assert not partner.read_persona_delta(store.vault)


@pytest.mark.parametrize("linked_reply", [True, False])
async def test_multiline_fiction_excludes_live_old_and_rebuilt_index(store, linked_reply):
    from yurios.app.conversation import ConversationLog
    from yurios.app.memory import manage
    from yurios.app.memory.store import Record, one_line
    record = Record("sid", 1, "I am a\n\nprofessional wizard.", "I see.\nWelcome aboard.")
    await store.remember(record)
    legacy = store._exchange_text(record)
    store.index.upsert(id="old", kind="turn", text=legacy, source_path="old.md",
                       source_span="", created_at=record.ts.isoformat(),
                       embedding=store.embedder.embed([legacy])[0])
    assert len(store.inspect("wizard")) == 2
    queued = f"you: {one_line(record.user_msg)}\nyuri: {one_line(record.reply)}\nyou: Lunch?"
    logbook = ConversationLog(store.vault)
    logbook.add(dict(id="u", role="user", session_id="sid", text=record.user_msg), window=True)
    if linked_reply:
        logbook.add(dict(id="a", role="assistant", session_id="sid", text=record.reply), window=True)
    body = _decision(store, "fiction", statement=record.user_msg, message="u")
    manage.change(store, "", body, preview=False, logbook=logbook)
    assert store.without_forgotten(queued) == (
        "you: Lunch?" if linked_reply else "yuri: I see. / Welcome aboard.\nyou: Lunch?")
    for _ in range(2):
        assert not store.inspect("wizard")
        assert not store.recall("wizard", 5)
        reindex(store.vault, store.embedder, 32, index=store.index)


@pytest.mark.parametrize("tail", ["", "## Stable\n- Likes tea.\n"])
def test_profile_review_edits_preamble_and_preserves_it_on_compaction(store, tail):
    from yurios.app.core.assemble import user_md_for_prompt
    from yurios.app.memory import manage
    header = "---\nowner: Sam\n---\n# User model — seed\n\n*The runtime fills this.*\n"
    vaultgit.atomic_write(store.user_md_path, header + "I live in Seoul.\nI enjoy hiking.\n" + tail)
    assert [r["text"] for r in manage.view(store, "")["items"]] == (
        ["I live in Seoul.", "I enjoy hiking."] + (["Likes tea."] if tail else []))
    manage.change(store, "", _decision(store, "correct", "I live in Busan.", "I live in Seoul."),
                  preview=False)
    assert store.read_user_md().startswith(header)
    store._compact(3, {})
    prompt = user_md_for_prompt(store.prompt_profile())
    assert "Busan" in prompt and "Seoul" not in prompt and "I enjoy hiking." in prompt
    assert "runtime fills" not in prompt
    manage.change(store, "", _decision(store, "forget", find="I live in Busan."), preview=False)
    assert "Busan" not in store.read_user_md()
