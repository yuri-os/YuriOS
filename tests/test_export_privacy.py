"""The scrub, attacked from both directions.

Outbound: canaries in every private surface, across the whole option matrix, plus
the specific ways a leak hides — reformatting, a manifest reference, a symlink, a
credential, an image's metadata.

Inbound: a `.PNG` from a stranger is the least trustworthy thing this runtime
touches, and its soul payload is a map of filename → file contents. Every way
that could be used to write outside `vault/soul/` is refused here.
"""
from __future__ import annotations

import ast
import json
import uuid
from pathlib import Path

import pytest
from PIL import Image, PngImagePlugin

from tests.support.cards import card_data, png_card, wrapper
from yurios.characters import CharacterImporter, CharacterRegistry
from yurios.characters.exporter import ExportOptions, build_export, preview_export
from yurios.characters.privacy import CardExportError, harvest, normalise
from yurios.characters.soulfiles import RETIRED_BOOTSTRAP, SoulPrivacyError, SoulReader


def make(tmp_path, *, name="subject", data=None, git=False):
    registry = CharacterRegistry(tmp_path / name)
    return CharacterImporter(registry, initialize_git=git).import_card(
        png_card(wrapper(data or card_data(), native=True)), character_id="subject")


def plant(record) -> dict[str, str]:
    """A distinct UUID phrase in every private surface, in every shape."""
    vault = record.paths.vault
    marks = {key: f"the {uuid.uuid4().hex} matter that nobody else should ever read"
             for key in ("user", "memory_md", "summary", "facts", "forgotten",
                         "episodic", "goals", "situation", "beliefs", "state",
                         "corpus", "traces", "prompts", "knowledge")}
    (vault / "soul" / "USER.md").write_text(
        f"---\nsoul: user\n---\n\n# User\n\n## Who\n\n{marks['user']}\n")
    (vault / "soul" / "MEMORY.md").write_text(f"# Memory\n\n- {marks['memory_md']}\n")
    (vault / "memory" / "summary.md").write_text(f"# Summary\n\n{marks['summary']}\n")
    (vault / "memory" / "semantic" / "facts.md").write_text(f"# Facts\n\n- {marks['facts']}\n")
    (vault / "memory" / "semantic" / "forgotten.md").write_text(
        f"# Forgotten\n\n- {marks['forgotten']}\n")
    episodic = vault / "memory" / "episodic"
    episodic.mkdir(parents=True, exist_ok=True)
    (episodic / "2026-07-02.md").write_text(f"### 10:00\n\n{marks['episodic']}\n")
    (vault / "goals.md").write_text(f"# Goals\n\n- {marks['goals']}\n")
    (vault / "world" / "situation.md").write_text(f"# Now\n\n{marks['situation']}\n")
    (vault / "world" / "beliefs.jsonl").write_text(
        json.dumps({"claim": marks["beliefs"]}) + "\n")
    (vault / "state" / "quarantine.json").write_text(
        json.dumps({"pending": [{"text": marks["state"]}]}))
    knowledge = vault / "knowledge"
    knowledge.mkdir(parents=True, exist_ok=True)
    (knowledge / "note.md").write_text(f"# Note\n\n{marks['knowledge']}\n")
    record.paths.corpus.mkdir(parents=True, exist_ok=True)
    (record.paths.corpus / "turns.jsonl").write_text(
        json.dumps({"completion": marks["corpus"]}) + "\n")
    record.paths.traces.mkdir(parents=True, exist_ok=True)
    (record.paths.traces / "ticks.jsonl").write_text(
        json.dumps({"note": marks["traces"]}) + "\n")
    # The most sensitive file the build produces: every assembled prompt carries
    # USER.md and recalled memories verbatim (mind/promptlog.py). It is covered
    # today because `traces/` is a private surface and every *.jsonl under it is
    # canary-harvested — pinned here so a refactor that moves it cannot quietly
    # walk out of that coverage. Harvested soft rather than hard, because the
    # same string holds her card; the two tests below pin both halves of that.
    (record.paths.traces / "prompts.jsonl").write_text(
        json.dumps({"messages": [{"role": "system",
                                  "content": marks["prompts"]}]}) + "\n")
    return marks


OPTION_MATRIX = [
    ExportOptions(),
    ExportOptions(spec="v2"),
    ExportOptions(include_soul=False),
    ExportOptions(attribution=False, timestamps=False),
    ExportOptions(fit="cover"),
    ExportOptions(fit="none", spec="v2", include_soul=False),
]


@pytest.mark.parametrize("options", OPTION_MATRIX, ids=lambda o: f"{o.spec}-{o.fit}-soul{int(o.include_soul)}")
def test_no_canary_survives_any_option_combination(tmp_path, options):
    record = make(tmp_path)
    marks = plant(record)

    result = build_export(record, options)

    blob = result.png.decode("latin-1")
    flat = json.dumps(result.card, ensure_ascii=False)
    for surface, phrase in marks.items():
        assert phrase not in blob, f"{surface} leaked into the bytes"
        assert phrase not in flat, f"{surface} leaked into the card"


def test_a_leak_lifted_into_a_soul_file_stops_the_export(tmp_path):
    record = make(tmp_path)
    marks = plant(record)
    persona = record.paths.vault / "soul" / "PERSONA.md"
    persona.write_text(persona.read_text().rstrip() + f"\n\n{marks['user']}\n")

    with pytest.raises(CardExportError) as caught:
        build_export(record)
    assert caught.value.code == "review_required"
    assert caught.value.overlaps


def test_the_same_leak_reformatted_is_still_caught(tmp_path):
    """Rewrapping and recapitalising is how a lifted passage hides from `in`."""
    record = make(tmp_path)
    marks = plant(record)
    mangled = marks["user"].upper().replace(" ", "\n   ", 3)
    persona = record.paths.vault / "soul" / "PERSONA.md"
    persona.write_text(persona.read_text().rstrip() + f"\n\n{mangled}\n")

    with pytest.raises(CardExportError) as caught:
        build_export(record)
    assert caught.value.code == "review_required"


def test_review_is_required_before_a_grown_overlap_ships(tmp_path):
    record = make(tmp_path)
    marks = plant(record)
    persona = record.paths.vault / "soul" / "PERSONA.md"
    persona.write_text(persona.read_text().rstrip() + f"\n\n{marks['user']}\n")

    with pytest.raises(CardExportError):
        build_export(record)                                   # fails closed
    result = build_export(record, ExportOptions(acknowledged=True))
    assert result.png                                          # a human said yes
    assert any(w.code == "soul_overlap_acknowledged" for w in result.warnings)


def test_the_preview_renders_overlaps_instead_of_refusing(tmp_path):
    """The pane whose job is to show you what needs reviewing cannot also refuse."""
    record = make(tmp_path)
    marks = plant(record)
    persona = record.paths.vault / "soul" / "PERSONA.md"
    persona.write_text(persona.read_text().rstrip() + f"\n\n{marks['user']}\n")

    result = preview_export(record)

    assert any(w.code == "review_required" for w in result.warnings)
    assert result.privacy.soul_overlaps


def test_a_manifest_reference_at_a_private_file_is_refused(tmp_path):
    record = make(tmp_path)
    manifest = record.paths.vault / "soul" / "soul.yaml"
    manifest.write_text(manifest.read_text().replace(
        "personality: PERSONA.md@personality", "personality: USER.md"))

    with pytest.raises(CardExportError) as caught:
        build_export(record)
    assert caught.value.code == "manifest"
    assert "USER.md" in caught.value.surface


def test_runtime_only_in_the_manifest_widens_the_denylist(tmp_path):
    record = make(tmp_path)
    manifest = record.paths.vault / "soul" / "soul.yaml"
    manifest.write_text(manifest.read_text().replace(
        "runtime_only:\n", "runtime_only:\n  - NOTES.md\n"))

    with pytest.raises(CardExportError) as caught:
        build_export(record)
    assert "NOTES.md" in caught.value.surface


def test_the_reader_jail_refuses_every_way_out(tmp_path):
    record = make(tmp_path)
    soul = record.paths.vault / "soul"
    soul.joinpath("NOTES.md").unlink()
    soul.joinpath("NOTES.md").symlink_to("/etc/hostname")
    reader = SoulReader(soul, forbidden=frozenset({"USER.md", "MEMORY.md"}))

    for name in ("USER.md", "MEMORY.md", "../../../.env", "..",
                 "sub/dir.md", "NOTES.md"):
        with pytest.raises(SoulPrivacyError):
            reader.body(name)


def test_a_credential_is_a_hard_block_at_any_length(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-canary-9f2b71")
    record = make(tmp_path)
    notes = record.paths.vault / "soul" / "NOTES.md"
    notes.write_text("Notes\n\nkey sk-canary-9f2b71 pasted here by accident\n")

    with pytest.raises(CardExportError) as caught:
        build_export(record, ExportOptions(acknowledged=True))
    assert caught.value.code == "leak"
    assert "OPENROUTER_API_KEY" in caught.value.surface
    # It still says where, so you can go and take it out — and never the key.
    [hit] = caught.value.overlaps
    assert not hit.overridable
    assert any(spot.field == "soul/NOTES.md" and spot.line == 3 for spot in hit.where)
    assert "sk-canary-9f2b71" not in str(caught.value)
    assert "sk-canary-9f2b71" not in json.dumps(caught.value.to_dict())


def test_a_distinctive_user_name_waits_for_a_human_who_can_see_where(tmp_path):
    record = make(tmp_path)
    scenario = record.paths.vault / "soul" / "SCENARIO.md"
    scenario.write_text(scenario.read_text().replace(
        "A rainlit library.", "A rainlit library. She calls you Sam."))

    with pytest.raises(CardExportError) as caught:
        build_export(record, user_name="Sam")
    assert caught.value.code == "review_required"
    [hit] = [o for o in caught.value.overlaps if "name" in o.surface]
    assert hit.hard and hit.overridable
    spot = next(s for s in hit.where if s.field == "soul/SCENARIO.md")
    assert (spot.before.endswith("She calls you "), spot.match) == (True, "Sam")
    first = hit.where[0]
    assert f"first at {first.field} line {first.line}" in str(caught.value)

    result = build_export(record, ExportOptions(acknowledged=True), user_name="Sam")
    assert result.png
    assert [w.code for w in result.warnings].count("privacy_override") == 1


def test_a_name_that_is_also_a_word_points_at_the_word(tmp_path):
    """USER_NAME=Grant, and the stock slow-burn block says "never yours to grant
    alone". A person sees the coincidence at once and the machine cannot, so the
    refusal has to show the line — and the person has to be able to ship her."""
    from yurios import blocks as blockstore

    record = make(tmp_path)
    blockstore.install(record.paths.vault, "slow-burn",
                       blockstore.library_files("slow-burn"), author="library", now=0.0)

    with pytest.raises(CardExportError) as caught:
        build_export(record, user_name="Grant")
    assert caught.value.code == "review_required"
    [hit] = caught.value.overlaps
    [spot] = hit.where
    assert (spot.field, spot.match) == ("blocks/slow-burn/BLOCK.md", "grant")
    assert spot.before.endswith("never yours to ") and spot.after.startswith(" alone.")
    lines = blockstore.library_files("slow-burn")["BLOCK.md"].splitlines()
    assert "yours to grant alone" in lines[spot.line - 1]

    assert build_export(record, ExportOptions(acknowledged=True), user_name="Grant").png


def test_the_preview_shows_a_name_instead_of_refusing(tmp_path):
    record = make(tmp_path)
    scenario = record.paths.vault / "soul" / "SCENARIO.md"
    scenario.write_text(scenario.read_text().replace(
        "A rainlit library.", "A rainlit library. She calls you Sam."))

    result = preview_export(record, user_name="Sam")

    assert any(w.code == "review_required" for w in result.warnings)
    assert result.privacy.hits[0].where


def test_a_generic_user_name_is_not_a_canary(tmp_path):
    """USER_NAME defaults to "you"; blocking on it would refuse every card."""
    record = make(tmp_path)
    for generic in ("you", "user", "me"):
        result = build_export(record, ExportOptions(acknowledged=True),
                              user_name=generic)
        assert result.png


def test_image_metadata_cannot_smuggle_a_canary(tmp_path):
    record = make(tmp_path)
    marks = plant(record)
    record.paths.selfies.mkdir(parents=True, exist_ok=True)
    info = PngImagePlugin.PngInfo()
    info.add_text("prompt", marks["corpus"])
    Image.new("RGB", (300, 400)).save(record.paths.selfies / "s.png", "PNG", pnginfo=info)

    result = build_export(record, ExportOptions(image="selfie:s.png"))

    assert marks["corpus"] not in result.png.decode("latin-1")
    assert result.privacy.image["stripped"] == ["prompt"]


def test_harvest_is_bounded_and_finds_every_surface(tmp_path):
    record = make(tmp_path)
    marks = plant(record)
    canaries = harvest(record.paths.root, user_name="Sam")

    assert 0 < len(canaries) <= 4000
    found = {normalise(marks[key]) in {c.text for c in canaries} for key in marks}
    assert found == {True}, "a private surface was not harvested"


def test_the_assembled_prompt_is_harvested_soft_and_the_human_turn_hard(tmp_path):
    """The prompt log holds her card and your private files in one string.

    So a canary cut from it cannot be trusted to mean "leak" the way one cut
    from USER.md can — but it must still be *harvested*, because a document she
    was handed mid-conversation may live nowhere else. Soft is the answer to
    both. Your own typed turn is not prompt scaffolding and stays hard.
    """
    record = make(tmp_path)
    marks = plant(record)
    (record.paths.traces / "prompts.jsonl").write_text(
        json.dumps({"messages": [{"role": "system", "content": marks["prompts"]},
                                 {"role": "user", "content": marks["traces"]}]}) + "\n")

    by_text = {c.text: c for c in harvest(record.paths.root, user_name="Sam")}

    assert by_text[normalise(marks["prompts"])].hard is False
    assert by_text[normalise(marks["traces"])].hard is True


def test_her_own_persona_coming_back_off_the_prompt_log_is_not_a_block(tmp_path):
    """The refusal this fixes, in miniature.

    The assembler joins her preamble to her PERSONA, so a window cut from the
    prompt log lands across a seam that exists in no soul file — and the
    soul-overlap downgrade, which works by containment, cannot see the span is
    hers. Harvested hard, that is an unappealable block on a character whose
    only crime is having been talked to.
    """
    record = make(tmp_path)
    plant(record)
    persona = (record.paths.vault / "soul" / "PERSONA.md").read_text().strip()
    seam = f"(The character is everything below.) {persona}"
    record.paths.corpus.mkdir(parents=True, exist_ok=True)
    (record.paths.corpus / "turns.jsonl").write_text(
        json.dumps({"messages": [{"role": "system", "content": seam}]}) + "\n")

    result = build_export(record)                      # no refusal at all

    assert result.png
    assert not result.privacy.hits


def test_a_retired_cold_open_is_card_prose_not_a_leak(tmp_path):
    """She said hello, so her greeting is in the transcript — and the card still
    ships it as `first_mes`. Retirement moves the bootstrap into `soul/onboarded/`
    (§5.4), which took it out of the soul-overlap haystack and left the scrub
    matching her own opening line against a private surface with nothing to
    compare it to: a hard block on every character who had ever been greeted."""
    record = make(tmp_path)
    plant(record)
    soul = record.paths.vault / "soul"
    # Long enough to be a canary at all: the scrub ignores anything under
    # MIN_CANARY_WORDS, and "You made it." is not what a real cold open reads
    # like — the one that triggered this was four paragraphs.
    greeting = ("The connection settles and a small room resolves around her, "
                "low warm light, rain tracing the window, a city below that never "
                "turns itself off. She has been waiting a while, and would have "
                "waited longer.")
    (soul / RETIRED_BOOTSTRAP).parent.mkdir(parents=True, exist_ok=True)
    (soul / RETIRED_BOOTSTRAP).write_text(
        f"---\nsoul: bootstrap\nconsumed_once: true\n---\n\n# Bootstrap\n\n"
        f"## Cold open\n\n{greeting}\n")
    (soul / "BOOTSTRAP.md").unlink()
    (record.paths.vault / "state" / "sessions.json").write_text(json.dumps(
        {"sessions": {"a": {"transcript": [{"role": "assistant", "content": greeting}]}}}))

    # Reviewable, not refused: the greeting is hers, so a human clears it once.
    with pytest.raises(CardExportError) as caught:
        build_export(record)
    assert caught.value.code == "review_required"

    result = build_export(record, ExportOptions(acknowledged=True))

    assert result.card["data"]["first_mes"].strip() == greeting
    assert not result.privacy.hits


def test_the_exporter_cannot_see_a_secret():
    """Layer separation, asserted against the AST rather than by convention.

    `privacy.py` reads `os.environ` because refusing a credential means knowing
    one. `exporter.py` — the module that decides what goes *into* the bytes —
    must not be able to reach one at all.
    """
    source = Path("yurios/characters/exporter.py").read_text()
    tree = ast.parse(source)
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
            imported.update(alias.name for alias in node.names)

    for forbidden in ("os", "dotenv", "environ", "Config", "ConnectionProfiles",
                      "ConnectionProfile"):
        assert forbidden not in imported, f"exporter.py must not import {forbidden}"
    assert "os.environ" not in source


# ------------------------------------------------------- hostile card payloads

def native_with_soul(files: dict) -> dict:
    return wrapper(card_data(extensions={"yurios": {
        "schema_version": 1, "soul": {"files": files, "encoding": "utf-8"}}}))


def soul_yaml() -> str:
    return (
        'name: "Planted"\ncreator: ""\ncharacter_version: "1.0.0"\nspec: v3\n'
        'canon: imported\nportrait: portrait.png\ntags: []\n'
        "fields:\n  description: CONSTITUTION.md#Identity\n"
        "  personality: PERSONA.md@personality\n  scenario: SCENARIO.md#Scenario\n"
        "  first_mes: BOOTSTRAP.md#Cold open\n  alternate_greetings: []\n"
        "  mes_example: EXAMPLES.md\n  system_prompt: CONSTITUTION.md#Voice law\n"
        "  post_history_instructions: CONSTITUTION.md#Hard limits\n"
        "  creator_notes: NOTES.md\n  character_book: WORLD.md\n"
        "runtime_only:\n  - MEMORY.md\n  - USER.md\n")


GOOD_FILES = {
    "soul.yaml": soul_yaml(),
    "CONSTITUTION.md": "---\nsoul: constitution\n---\n\n# C\n\n## Identity\n\nHer.\n\n"
                       "## Voice law\n\nPlain.\n\n## Hard limits\n\nNone.\n",
    "PERSONA.md": "---\nsoul: persona\npersonality: \"planted, exact\"\n---\n\n# P\n\n"
                  "## Appearance\n\nTall.\n\n## Manner\n\nQuiet.\n",
    "SCENARIO.md": "---\nsoul: scenario\n---\n\n# S\n\n## Scenario\n\nA room.\n",
    "EXAMPLES.md": "---\nsoul: examples\n---\n\n# E\n\n## Example 1\n\nhi\n",
    "WORLD.md": "---\nsoul: world\n---\n\n# W\n\n## Thing\n\nkeys: thing\nA thing.\n",
    "NOTES.md": "notes\n",
}


@pytest.mark.parametrize("filename", [
    "../../../.env",
    "../../portrait.png",
    ".git/hooks/post-commit",
    "sub/dir.md",
    "USER.md",
    "MEMORY.md",
    ".hidden.md",
    "script.sh",
    "soul.yaml.bak",
])
def test_a_hostile_soul_payload_never_writes_outside_the_soul(tmp_path, filename):
    files = {**GOOD_FILES, filename: "planted by a stranger"}
    registry = CharacterRegistry(tmp_path / "data")
    record = CharacterImporter(registry, initialize_git=False).import_card(
        png_card(native_with_soul(files)), character_id="planted")

    root = record.paths.root
    assert not (root.parent / ".env").exists()
    assert not (record.paths.vault / ".git" / "hooks" / "post-commit").exists()

    # `card.json` and `source-card.png` archive the card exactly as received —
    # that is the point of them, and `test_characters_importer` pins it. What
    # must never happen is the payload being *written out* as a file.
    archived = {record.paths.card_json, record.paths.source_card}
    for stray in root.rglob("*"):
        if not stray.is_file() or stray in archived or ".git" in stray.parts:
            continue
        text = stray.read_text(encoding="utf-8", errors="replace")
        assert "planted by a stranger" not in text, f"written to {stray.relative_to(root)}"


def test_a_hostile_payload_falls_back_to_synthesis_not_failure(tmp_path):
    files = {**GOOD_FILES, "USER.md": "planted"}
    registry = CharacterRegistry(tmp_path / "data")
    record = CharacterImporter(registry, initialize_git=False).import_card(
        png_card(native_with_soul(files)), character_id="planted")

    # the payload was rejected wholesale, so the card's prose was synthesised
    user_md = (record.paths.vault / "soul" / "USER.md").read_text()
    # a blank partner model: the seed phase line and not one learned bullet
    assert "early — " in user_md and "\n- " not in user_md
    assert (record.paths.vault / "soul" / "CONSTITUTION.md").is_file()


def test_an_oversized_payload_value_is_rejected(tmp_path):
    files = {**GOOD_FILES, "NOTES.md": "x" * (300 * 1024)}
    registry = CharacterRegistry(tmp_path / "data")
    record = CharacterImporter(registry, initialize_git=False).import_card(
        png_card(native_with_soul(files)), character_id="planted")
    assert len((record.paths.vault / "soul" / "NOTES.md").read_text()) < 300 * 1024


def test_a_mismatched_digest_is_rejected(tmp_path):
    card = wrapper(card_data(extensions={"yurios": {
        "schema_version": 1,
        "soul": {"files": GOOD_FILES, "encoding": "utf-8",
                 "sha256": {"NOTES.md": "0" * 64}}}}))
    registry = CharacterRegistry(tmp_path / "data")
    record = CharacterImporter(registry, initialize_git=False).import_card(
        png_card(card), character_id="planted")

    assert (record.paths.vault / "soul" / "NOTES.md").read_text() != "notes\n"


def test_a_digest_for_an_unknown_file_is_rejected(tmp_path):
    card = wrapper(card_data(extensions={"yurios": {
        "schema_version": 1,
        "soul": {"files": GOOD_FILES, "encoding": "utf-8",
                 "sha256": {"unknown.md": "0" * 64}}}}))
    registry = CharacterRegistry(tmp_path / "data")
    record = CharacterImporter(registry, initialize_git=False).import_card(
        png_card(card), character_id="planted")

    assert (record.paths.vault / "soul" / "NOTES.md").read_text() != "notes\n"


def test_a_payload_whose_manifest_does_not_resolve_is_rejected(tmp_path):
    files = {key: value for key, value in GOOD_FILES.items() if key != "WORLD.md"}
    registry = CharacterRegistry(tmp_path / "data")
    record = CharacterImporter(registry, initialize_git=False).import_card(
        png_card(native_with_soul(files)), character_id="planted")

    # synthesised instead, so the runtime can still load her
    assert (record.paths.vault / "soul" / "WORLD.md").is_file()
    from yurios.app.core.soul import SoulLoader
    assert SoulLoader(record.paths.vault / "soul").load().name


def test_a_good_payload_is_written_verbatim(tmp_path):
    registry = CharacterRegistry(tmp_path / "data")
    record = CharacterImporter(registry, initialize_git=False).import_card(
        png_card(native_with_soul(GOOD_FILES)), character_id="planted")

    soul = record.paths.vault / "soul"
    assert (soul / "PERSONA.md").read_text() == GOOD_FILES["PERSONA.md"]
    assert (soul / "CONSTITUTION.md").read_text() == GOOD_FILES["CONSTITUTION.md"]
    user_md = (soul / "USER.md").read_text()
    # a blank partner model: the seed phase line and not one learned bullet
    assert "early — " in user_md and "\n- " not in user_md
    # BOOTSTRAP.md was absent from the payload, so she gets a fresh cold open
    assert (soul / "BOOTSTRAP.md").is_file()


def test_privacy_harvest_catches_dotenv_secrets_and_pattern_credentials(tmp_path, monkeypatch):
    """HIGH-12: credentials living only in `.env` (never exported to `os.environ`)
    and pattern-matched secrets are non-overridable hard hits in `assay()`."""
    from yurios.characters import privacy

    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text(
        "OWNER_TOKEN=house-owner-token-secret-value-1234567890\n"
        "CUSTOM_PROFILE_SECRET=my-custom-profile-bearer-secret-9999\n",
        encoding="utf-8",
    )
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True)
    (data_dir / "connections.json").write_text(
        json.dumps({"profiles": [{"name": "p", "api_key_env": "CUSTOM_PROFILE_SECRET"}]}),
        encoding="utf-8",
    )
    char_root = data_dir / "characters" / "yuri"
    (char_root / "vault" / "soul").mkdir(parents=True)

    canaries = privacy.harvest(char_root)
    hard_env, _ = privacy.assay(
        {"description": "leaked house-owner-token-secret-value-1234567890 and my-custom-profile-bearer-secret-9999"},
        canaries,
    )
    surfaces = {h.surface for h in hard_env}
    assert "the OWNER_TOKEN credential" in surfaces
    assert "the CUSTOM_PROFILE_SECRET credential" in surfaces
    assert all(not h.overridable and h.excerpt == privacy.REDACTED for h in hard_env)

    # Pattern detector catches secrets even when not present in .env or os.environ.
    hard_pat, _ = privacy.assay(
        {"description": "key sk-or-v1-abcdefghijklmnopqrstuvwxyz0123456789 and bot 123456789:ABCDEFGHIJKLMNOPQRSTUVWXYZabcdef"},
        [],
    )
    pat_surfaces = {h.surface for h in hard_pat}
    assert "an OpenRouter API key" in pat_surfaces
    assert "a Telegram bot token" in pat_surfaces
    assert all(not h.overridable and h.excerpt == privacy.REDACTED for h in hard_pat)
