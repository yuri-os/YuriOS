"""Choices, sources and explicit style through the real loop (SPEC §43)."""
import pytest
from starlette.testclient import TestClient

from yurios.app.conversation_style import Style
from yurios.mind import acts, goalwork, questions
from yurios.mind.interests import Interests

from .conftest import SIM_START, ScriptedUtility, VirtualClock, make_mind
from .test_delivery_chain import _house

ASK = ('use ask_user {"question":"Rooftop or café?", "choices":["rooftop","café"],'
       '"missing_detail":"location"}')


async def waiting(cfg, vault):
    rig = make_mind(cfg, vault, utility=ScriptedUtility(ASK))
    g = rig.mind.goals.add("make a picture of us", priority=.9)
    await rig.mind.tick()
    task = rig.mind.goals.get(g.id)
    assert task.state == "waiting" and task.meta["question"]["text"] == "Rooftop or café?"
    return rig, g.id


async def test_ask_once_wait_through_restart_then_continue(cfg, seeded_vault):
    rig, gid = await waiting(cfg, seeded_vault)
    rig.clock.advance(60)
    await rig.mind.tick()
    assert len(rig.post.messages) == 1
    key = rig.post.messages[0]["question_id"]
    rig = make_mind(cfg, seeded_vault, clock=rig.clock)
    for line in ["I went to the café yesterday.", "Either rooftop or café", "not the café"]:
        rig.say(line)
        rig.clock.advance(3600)
        await rig.mind.tick()
        acts.wake_goal(rig.mind, gid)
        assert rig.mind.goals.get(gid).state == "waiting"
    assert not rig.post.messages
    rig.say("Let's go with the cafe.")
    await rig.mind.tick()
    task = rig.mind.goals.get(gid)
    assert task.meta["answer"]["value"] == "café"
    assert task.state == "active"
    assert "ask_user" not in goalwork.step_offer(None, task).tools
    assert not await questions.answer(rig.mind, gid, key, "rooftop")
    assert len([g for g in rig.mind.goals.all() if g.text == task.text]) == 1
    assert '"location": "café"' in await goalwork.context(rig.mind, task)
    assert '"location": "café"' in goalwork.anchor(rig.mind, task)


async def test_choice_while_held_never_sends(cfg, seeded_vault):
    rig, gid = await waiting(cfg, seeded_vault)
    rig.clock.advance(14*3600)
    await rig.mind.tick()
    assert rig.mind.goals.get(gid).meta["question"]["retry_at"] > rig.clock.now()
    # Never delivered, so a bare choice is about something else (§43.3)…
    rig.say("the rooftop")
    await rig.mind.tick()
    assert "answer" not in rig.mind.goals.get(gid).meta
    # …and only a stated decision answers it ahead of time.
    rig.say("Let's go with the rooftop.")
    await rig.mind.tick()
    assert rig.mind.goals.get(gid).meta["answer"]["value"] == "rooftop"
    assert not rig.post.messages


@pytest.mark.parametrize("cancel", [False, True])
async def test_owner_choice_is_scoped_and_idempotent(cfg, seeded_vault, cancel):
    rig, gid = await waiting(cfg, seeded_vault)
    app, rt = _house(cfg, seeded_vault, rig.clock)
    rig.clock.advance(60)
    await rt.mind.tick()
    client = TestClient(app)
    url = "/api/mind/questions"
    q, = client.get(url).json()["items"]
    url += "/" + q["id"]
    payload = dict(goal=gid, value="the pier | after sunset", cancel=cancel)
    assert client.post(url, json=dict(payload, goal="another")).status_code == 409
    assert client.post(url, json=payload).is_success
    assert client.post(url, json=payload).status_code == 409
    g = rt.mind.goals.get(gid)
    assert g.state == ("abandoned" if cancel else "active")
    assert g.meta["answer"]["value"] == payload["value"]


async def test_scoped_style_in_owner_prompts_and_undo(cfg, seeded_vault):
    clock = VirtualClock(SIM_START.timestamp())
    app, rt = _house(cfg, seeded_vault, clock)
    rt.mind = None
    brain = rt.brain
    session = brain.resolve_session(None)
    client = TestClient(app, headers={"X-Room-Session": session})
    url = "/api/memory/style"

    def apply(scope, **values):
        resp = client.post(url, json=dict(values=values, scope=scope,
                           confirm=True, expires=clock.now()+600))
        assert resp.is_success, resp.text
        return resp.json()

    assert client.post(url, json=dict(scope="always", values={"questions":"more"})).status_code == 422
    assert client.post(url, json=dict(scope="reply", values={"background":"pause"})).status_code == 422
    apply("always", questions="more", playfulness="more")
    apply("session", initiative="lead")
    timed = apply("until", questions="fewer", interruptions="quiet")
    assert rt.turns.greet_is_moot(session)
    apply("reply", reply_length="terse", listening="listen")
    _, ambient = await brain._assemble(session, "hello", window=[], lore=[])
    assert "Just listen." not in str(ambient.messages)
    _, prompt, _ = await brain._open(session, "hello", again=False)
    final = prompt.messages[-1]["content"]
    for phrase in ("Avoid routine", "Just listen.", "very short", "concrete idea", "Be playful"):
        assert phrase in final
    assert len(client.get(url).json()["items"]) == 3
    with brain.turn_context(channel="text", session_id=session):
        reply = "".join([t async for t in brain.stream_reply(session, "hello")])
        await brain.persist(session, "hello", reply)
    assert len(client.get(url).json()["items"]) == 2
    reopened = Style(seeded_vault)
    assert reopened.policy(clock.now())["questions"] == "fewer"
    assert reopened.policy(clock.now())["initiative"] == "balanced"
    clock.advance(601)
    assert reopened.policy(clock.now())["questions"] == "more"
    assert reopened.policy(clock.now())["interruptions"] == "normal"
    assert client.post(url, json={"dismiss":timed["items"][0]["id"]}).is_success
    assert not client.get(url).json()["items"]


async def test_independent_quiet_and_work_controls(cfg, seeded_vault):
    rig = make_mind(cfg, seeded_vault, utility=ScriptedUtility(ASK))
    loop = rig.mind
    g = loop.goals.add("make a picture of us", priority=.9)
    for field in ("background", "interruptions"):
        loop.store.style.apply(rig.clock.now(), "", scope="until", expires=rig.clock.now()+60,
                               values={field:"pause" if field == "background" else "quiet"},
                               confirm=False, dismiss="")
        await loop.tick()
        if field == "background":
            assert loop.goals.get(g.id).state == "pending"
            rig.clock.advance(61)
    assert loop.goals.get(g.id).state == "waiting"
    await loop.tick()
    assert not rig.post.messages
    rig.clock.advance(61)
    await loop.tick()
    assert len(rig.post.messages) == 1


def test_other_sessions_never_lock_a_room_out_of_its_settings(seeded_vault, monkeypatch):
    from yurios.app import conversation_style
    monkeypatch.setattr(conversation_style.vaultgit, "commit", lambda *a, **k: None)
    style, now = Style(seeded_vault), 1000.0

    def add(session, scope="session", **values):
        style.apply(now, session, scope=scope, values=values or {"questions": "fewer"},
                    expires=now + 600 if scope == "until" else 0, confirm=False, dismiss="")

    for i in range(conversation_style.MAX_ROWS):
        add(f"gone-{i % 3}")
    # Rows this room can neither see nor end must not count against it…
    assert not style.view(now, "new", "natural")["items"]
    add("new", questions="more")
    add("new", scope="until", interruptions="quiet")
    assert style.policy(now)["interruptions"] == "quiet"
    # …and they stay bounded, oldest first, however long the process runs.
    for i in range(conversation_style.MAX_HIDDEN * 2):
        add(f"gone-{i}")
    sessions = [r["session"] for r in style.rows if r["session"]]
    assert len(sessions) == conversation_style.MAX_HIDDEN + 1
    assert sessions[0] == f"gone-{conversation_style.MAX_HIDDEN - 1}"
    assert style.policy(now)["interruptions"] == "quiet"     # timed rows are never evicted
    # A room's own settings still have a ceiling it can see and clear: its
    # rows plus the one timed row every room shares.
    for _ in range(conversation_style.MAX_ROWS - 1):
        add("mine")
    with pytest.raises(ValueError, match="End an active setting"):
        add("mine")
    style.apply(now, "mine", scope="session", values={}, expires=0, confirm=False,
                dismiss=style.view(now, "mine", "natural")["items"][-1]["id"])
    add("mine")


@pytest.mark.parametrize("choices,said,sent,want", [
    # A choice may itself begin with a word a stated decision starts with.
    (["make it blue", "make it red"], "Make it blue", True, "make it blue"),
    (["make it blue", "make it red"], "make it red please", True, "make it red"),
    (["use the old camera", "buy a new one"], "use the old camera", True, "use the old camera"),
    (["I want pizza", "sushi"], "I want pizza", True, "I want pizza"),
    (["use the old camera", "buy a new one"], "Let's go with use the old camera", False,
     "use the old camera"),
    (["make it blue", "make it red"], "make it blue", False, "make it blue"),
    # The usual forms still work…
    (["rooftop", "café"], "Let's go with the rooftop", False, "rooftop"),
    (["rooftop", "café"], "Actually, let's go with the café", False, "café"),
    (["rooftop", "café"], "café please", True, "café"),
    (["rooftop", "café"], "I think the rooftop", True, "rooftop"),
    # …but a hedge is not a decision about a question she has not asked yet.
    (["rooftop", "café"], "I think the rooftop", False, ""),
    (["rooftop", "café"], "actually rooftop", False, ""),
    (["rooftop", "café"], "the rooftop", False, ""),
    # Ambiguity still settles nothing.
    (["blue", "make it blue"], "make it blue", True, "make it blue"),
    (["the park", "park"], "park", True, ""),
])
def test_a_choice_matches_as_typed(choices, said, sent, want):
    assert questions.match({"choices": choices}, said, explicit=not sent) == want


def test_interests_rotate_for_a_week_and_reopen_on_short_answers(cfg, seeded_vault):
    rig = make_mind(cfg, seeded_vault)
    loop = rig.mind
    loop._soul_drives = lambda: ["Green tea", "Film photography", "Railway stations"]
    loop.topics.embedder = None
    for _ in range(7):
        chosen = []
        for i in range(3):
            row = loop.interests.choose()
            assert row["source"] == "Character"
            chosen.append(row["title"])
            loop.topics.note(row["title"] + " again", origin="murmur")
            rig.clock.advance(600)
        assert len(set(chosen)) == 3
        assert not loop.interests.choose()
        loop.topics.note("Tea?", role="user")
        assert loop.interests.choose()["title"] == "Green tea"
        rig.clock.advance(86400)
    key = loop.interests.choose()["id"]
    assert loop.interests.set_aside(key)
    assert key not in {r["id"] for r in Interests(loop).view()}


def test_interests_require_an_existing_source(cfg, seeded_vault):
    rig = make_mind(cfg, seeded_vault)
    loop = rig.mind
    loop.workspace.write("film.md", "My study of film grain")
    loop.goals.add("film grain", meta={"made":["film.md"]})
    assert loop.interests.choose()["ref"] == "film.md"
    (seeded_vault / "workspace/film.md").unlink()
    assert all(r["ref"] != "film.md" for r in loop.interests.view())


@pytest.mark.parametrize("restart", [False, True])
async def test_committed_choice_reaches_original_goal(cfg, seeded_vault, restart):
    rig, gid = await waiting(cfg, seeded_vault)
    _, rt = _house(cfg, seeded_vault, rig.clock)
    rig.clock.advance(60)
    await rt.mind.tick()
    assert questions.pending(rt.mind)
    rig.clock.advance(5)
    await rt.turns.run("Let's go with the cafe.", channel="web")
    if restart:
        _, rt = _house(cfg, seeded_vault, rig.clock)
    await rt.mind.tick()
    goal = rt.mind.goals.get(gid)
    assert not questions.pending(rt.mind)
    assert goal.meta["answer"]["value"] == "café"


async def test_matching_choices_do_not_resolve_multiple_goals(cfg, seeded_vault):
    loop = make_mind(cfg, seeded_vault).mind
    for name in ("write a story", "paint a picture"):
        g = loop.goals.add(name)
        q = questions.prepare(loop, g.id, dict(question="Where?", choices=["café", "park"],
                                                missing_detail="location"))
        loop.goals.update(g.id, state="waiting", meta={"question":dict(q, sent=q["created"])})
    assert not await questions.hear(loop, "the park", "owner", "")
    assert len(questions.pending(loop)) == 2


@pytest.mark.parametrize("drive", ["Film photography", "Weather patterns", "Short fiction"])
async def test_delivered_murmur_retires_selected_subject_even_when_paraphrased(cfg, seeded_vault, drive):
    rig = make_mind(cfg, seeded_vault)
    loop = rig.mind
    loop._soul_drives = lambda: [drive, "Railway stations"]
    loop.topics.embedder = None
    first, _, _ = await acts.self_talk(loop)
    assert first["subject"] == loop.interests.choose()["id"]  # dropped

    async def deliver(cue, *, origin):
        assert drive in cue
        loop.topics.note("Rain again.", origin=origin)
        return True

    loop.speak = deliver
    await acts.self_talk(loop)
    assert loop.interests.choose()["title"] == "Railway stations"
    other = make_mind(cfg, seeded_vault, clock=rig.clock).mind
    other._soul_drives = loop._soul_drives
    assert other.interests.choose()["title"] == "Railway stations"


async def test_repeated_small_talk_gives_way_to_a_fresh_subject(cfg, seeded_vault):
    rig = make_mind(cfg, seeded_vault)
    loop = rig.mind
    loop._soul_drives = lambda: ["Green tea", "Coffee", "Film photography"]
    for line in ("Another cup of green tea", "Green tea is warm", "Coffee is brewing"):
        loop.topics.note(line, origin="murmur")
    rig.speak.connected = True
    acted, _, _ = await acts.self_talk(loop)
    assert acted["subject"] == next(r["id"] for r in loop.interests.view()
                                    if r["title"] == "Film photography")
    loop.topics.note("Tea?", role="user")
    assert loop.interests.choose()["title"] == "Green tea"


async def test_peer_cannot_answer_for_the_owner(cfg, seeded_vault):
    rig, gid = await waiting(cfg, seeded_vault)
    rig.clock.advance(60)
    await rig.mind.tick()
    rig.mind.bus.post("turn_committed", {"text":"café", "reply":"Okay",
                                        "speaker":{"is_user":False}}, source="peer")
    await rig.mind.tick()
    assert rig.mind.goals.get(gid).state == "waiting"
    rig.say("You choose")
    await rig.mind.tick()
    assert rig.mind.goals.get(gid).meta["answer"]["value"] == "You choose"


def _quiet(loop, clock, hours=6):
    loop.store.style.apply(clock.now(), "", scope="until", expires=clock.now() + hours * 3600,
                           values={"interruptions": "quiet"}, confirm=False, dismiss="")


async def test_quiet_holds_her_initiative_without_starving_other_work(cfg, seeded_vault):
    rig = make_mind(cfg, seeded_vault)
    loop = rig.mind
    own = loop.goals.add("tell them about the heron I saw", kind="reach_out", priority=1.0,
                         provenance="own-judgement:noticed")
    work = loop.goals.add("tidy my notes about film grain", priority=.7)
    _quiet(loop, rig.clock)
    results = []
    for _ in range(3):
        rig.clock.advance(600)
        results.append(((await loop.tick()).get("acted") or {}).get("result"))
    assert "quiet requested" not in results, results
    assert loop.goals.get(work.id).steps >= 1
    assert loop.goals.get(own.id).state == "pending"
    assert not rig.post.messages


async def test_quiet_never_holds_what_the_owner_asked_for(cfg, seeded_vault):
    rig = make_mind(cfg, seeded_vault)
    loop = rig.mind
    promised = loop.goals.add("tell them the train times, as I promised", kind="reach_out",
                              priority=1.0, commitment="single-minded",
                              provenance="promise:her-own-words")
    _quiet(loop, rig.clock)
    rig.clock.advance(60)
    acted = (await loop.tick()).get("acted") or {}
    assert acted.get("goal") == promised.id and acted.get("result") != "quiet requested", acted


async def test_answer_at_the_horizon_restarts_it(cfg, seeded_vault):
    steps = int(cfg.mind_goal_max_steps)
    rig = make_mind(cfg, seeded_vault, utility=ScriptedUtility(
        *["think: looked around"] * (steps - 1), ASK, *["think: working on it"] * steps))
    loop = rig.mind
    g = loop.goals.add("make a picture of us", priority=.9)
    for _ in range(steps):
        await loop.tick()
        rig.clock.advance(3700)
    asked = loop.goals.get(g.id)
    assert asked.steps == steps and asked.meta.get("question")
    await loop.tick()                          # deliver it
    rig.say("Let's go with the cafe.")
    await loop.tick()
    answered = loop.goals.get(g.id)
    assert answered.meta["answer"]["step"] == steps
    assert goalwork.step_limit(loop, answered) == 2 * steps
    # The answering tick already took one step; she has a whole horizon after
    # the choice, not the one step that was left before it.
    while loop.goals.get(g.id).steps < 2 * steps - 1:
        assert loop.goals.get(g.id).state == "active"
        rig.clock.advance(3700)
        await loop.tick()
    assert loop.goals.get(g.id).state == "active"
    rig.clock.advance(3700)
    await loop.tick()
    parked = loop.goals.get(g.id)
    assert parked.steps == 2 * steps and parked.state == "waiting"


async def test_a_late_result_stays_with_a_goal_waiting_on_a_choice(cfg, seeded_vault):
    rig, gid = await waiting(cfg, seeded_vault)
    rig.mind.bus.post("task_completion", {"goal_id": gid, "by": "mind", "kind": "selfie",
                                          "image_url": "/selfies/late.png", "id": "s1"})
    await rig.mind.tick()
    goal = rig.mind.goals.get(gid)
    assert goal.state == "waiting" and goal.meta.get("question")
    assert goal.product.get("image_url") == "/selfies/late.png"
    assert not [g for g in rig.mind.goals.all() if g.provenance.startswith("followup:")]


def test_a_plan_set_aside_is_still_hers_to_work(cfg, seeded_vault):
    from yurios.mind.goals import OWN_JUDGEMENT
    rig = make_mind(cfg, seeded_vault)
    loop = rig.mind
    plan = loop.goals.add("learn the names of the station clocks", priority=.9,
                          provenance=OWN_JUDGEMENT[0] + "curious")
    row = next(r for r in loop.interests.view() if r["ref"] == plan.id)
    assert loop.interests.set_aside(row["id"])
    assert row["id"] not in {r["id"] for r in loop.interests.view()}
    assert loop.interests.is_aside(plan.text)
    assert loop.goals.get(plan.id).state == "pending"
