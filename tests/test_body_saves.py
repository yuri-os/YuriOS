"""A body that is malformed, or leaves the field out, changes nothing (SPEC §11.6).

A `PUT …/setting` without `setting` read as "" once deleted where she is and
answered 200, and seventeen routes answered a malformed body with a 500.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from yurios.characters.studio import Draft

from .test_studio_routes import node  # noqa: F401 — the fixture

HER = "/api/characters/subject"
ROOT = Path(__file__).resolve().parents[1]

#: Every save where an empty value deletes something or switches it off.
SAVES = [
    ("PUT", f"{HER}/setting", "setting"),
    ("PUT", f"{HER}/selfie-prompts", "profile"),
    ("PATCH", f"{HER}/loop", "enabled"),
    ("PUT", "/api/house/mcp-servers", "servers"),
    ("PUT", "/api/house/selfie-overlay", "text"),
    ("PUT", "/api/house/civitai-key", "key"),
    ("PUT", "/api/house/huggingface-token", "key"),
    ("POST", "/api/house/checkpoints/link", "link"),
]


@pytest.fixture
def client(node, monkeypatch, tmp_path):  # noqa: F811
    env = tmp_path / ".env"
    env.write_text("")
    monkeypatch.setenv("YURIOS_ENV_FILE", str(env))
    return node[0]


@pytest.mark.parametrize("method, url, field", SAVES)
def test_a_save_that_leaves_its_field_out_is_refused(client, method, url, field):
    refused = client.request(method, url, json={"scope": "her", "somethingelse": 1})
    assert refused.status_code == 422 and field in refused.text


@pytest.mark.parametrize("body", [b"not json", b"", b"[1, 2]", b"null", b'"x"', b"\xff"])
@pytest.mark.parametrize("method, url", [
    *((m, u) for m, u, _ in SAVES),
    ("PATCH", f"{HER}/studio"), ("PATCH", f"{HER}/controls"), ("PATCH", f"{HER}/profile"),
    ("PATCH", f"{HER}/brain"), ("PUT", f"{HER}/body"), ("PUT", f"{HER}/selfie-templates"),
    ("POST", f"{HER}/portrait"), ("POST", f"{HER}/export"), ("POST", "/api/characters"),
])
def test_a_malformed_body_is_a_400(client, method, url, body):
    answer = client.request(method, url, content=body,
                            headers={"content-type": "application/json"})
    assert answer.status_code == 400, answer.text


def test_her_setting_survives_a_save_without_it(client):
    client.put(f"{HER}/setting", json={"setting": "The reading room, late."})
    for wrong in ({}, {"seting": "x"}, {"setting": None}, {"setting": ["x"]}):
        assert client.put(f"{HER}/setting", json=wrong).status_code == 422
    assert client.get(f"{HER}/setting").json()["setting"] == "The reading room, late."


def test_the_loop_switches_take_only_true_or_false(client, node):  # noqa: F811
    before = node[1].get("subject").loops.mind
    for wrong in ({"mind": "false"}, {"mind": None}, {"mind": 0}):
        assert client.patch(f"{HER}/controls", json=wrong).status_code == 422
    assert node[1].get("subject").loops.mind == before


def test_a_studio_save_keeps_what_it_does_not_name(client):
    before = client.get(f"{HER}/studio").json()["draft"]
    saved = client.patch(f"{HER}/studio", json={"draft": {"manner": "Slow and exact."}})
    assert saved.status_code == 200, saved.text
    after = client.get(f"{HER}/studio").json()["draft"]
    assert after["manner"] == "Slow and exact."
    changed = {k for k in before if before[k] != after[k]}
    assert changed <= {"manner", "description"}          # `description` is derived

    for wrong in ({"draft": {}}, {"draft": None}, {"draft": {"tags": "one"}},
                  {"draft": {"manner": ["x"]}}, {"drft": {"manner": "x"}}):
        assert client.patch(f"{HER}/studio", json=wrong).status_code == 422, wrong
    assert client.get(f"{HER}/studio").json()["draft"] == after


def test_a_field_sent_empty_is_still_emptied():
    base = Draft(name="Mika", manner="Slow.", tags=["a"])
    draft = Draft.from_sent({"manner": "", "tags": []}, base)
    assert (draft.name, draft.manner, draft.tags) == ("Mika", "", [])
    assert (base.manner, base.tags) == ("Slow.", ["a"])


def test_every_route_reads_its_body_through_the_one_reader():
    """A bare `request.json()` is a 500 on the first malformed body."""
    bare = []
    for path in (ROOT / "yurios").rglob("*.py"):
        lines = path.read_text(encoding="utf-8").splitlines()
        for i, line in enumerate(lines):
            if re.search(r"await request\.json\(\)", line) and lines[i - 1].strip() != "try:":
                bare.append(f"{path.relative_to(ROOT)}:{i + 1}")
    assert not bare, "use security.json_object: " + ", ".join(bare)
