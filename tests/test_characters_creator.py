from __future__ import annotations

from yurios.characters import CharacterRegistry, Draft, create_character


def test_created_character_seeds_the_document_editing_skill(tmp_path):
    record = create_character(
        CharacterRegistry(tmp_path), Draft(name="New Character"), initialize_git=False)

    skill = (record.paths.vault / "skills" / "document-editing" / "SKILL.md").read_text(
        encoding="utf-8")
    assert "name: document-editing" in skill
    assert "Call `read_note` before changing" in skill


def test_template_development_survives_studio_prompts_and_native_cards(tmp_path):
    from yurios.app.core.assemble import soul_preamble
    from yurios.app.core.soul import SoulLoader
    from yurios.characters import CharacterImporter
    from yurios.characters.creator import template_draft
    from yurios.characters.exporter import build_export
    from yurios.characters.studio import apply_draft, read_draft

    registry = CharacterRegistry(tmp_path)
    original = template_draft()
    assert original.inner_life and original.growth and len(original.drives) == 5
    record = create_character(registry, Draft.from_sent(original.to_dict()))
    draft, _ = read_draft(record)
    assert draft.inner_life == original.inner_life and draft.growth == original.growth
    draft.growth = "Try new ways to share a poem with {{user}}."
    apply_draft(record, draft)
    apply_draft(record, read_draft(record)[0])
    soul = SoulLoader(record.paths.vault / "soul", "Lee").load()
    assert soul.backbone.count("share a poem with Lee") == 1
    assert "share a poem with Lee" in soul_preamble(soul, user_md="", user_name="Lee")
    card = build_export(record)
    assert card.card["data"]["description"] == draft.description
    copy = CharacterImporter(registry).import_card(card.png, character_id="copy")
    assert read_draft(copy)[0].inner_life == original.inner_life
    assert read_draft(copy)[0].growth == draft.growth


def test_optional_development_fields_leave_unmapped_prose_alone(tmp_path):
    from yurios.characters.studio import apply_draft, read_draft

    record = create_character(CharacterRegistry(tmp_path), Draft(name="Visitor"))
    path = record.paths.vault / "soul" / "PERSONA.md"
    path.write_text(path.read_text() + "\n## Growth\n\nUnused draft.\n")
    draft, _ = read_draft(record)
    assert not draft.growth and not draft.inner_life
    draft.inner_life = "Collects old postcards."
    apply_draft(record, draft)
    assert "Unused draft." in path.read_text()
    assert read_draft(record)[0].inner_life == draft.inner_life
    assert not read_draft(record)[0].growth


def test_bundled_yuri_matches_the_authored_development_sections(tmp_path):
    from yurios.characters import CharacterImporter
    from yurios.characters.creator import SOUL_SRC, template_draft
    from yurios.characters.studio import read_draft

    template = template_draft()
    source = (SOUL_SRC.parent / "cards/yuri.png").read_bytes()
    record = CharacterImporter(CharacterRegistry(tmp_path)).import_card(source)
    draft, _ = read_draft(record)
    assert (draft.inner_life, draft.growth, draft.drives) == (
        template.inner_life, template.growth, template.drives)


def test_opting_in_development_sections_preserves_yaml_comments(tmp_path):
    from yurios.characters.studio import apply_draft, read_draft

    record = create_character(CharacterRegistry(tmp_path), Draft(name="Archivist"))
    manifest = record.paths.vault / "soul" / "soul.yaml"
    manifest.write_text(manifest.read_text().replace(
        "  personality:",
        "  # Keep this hand-written comment.\n  personality:",
    ))
    draft, _ = read_draft(record)
    draft.inner_life = "Collects brass compasses."
    apply_draft(record, draft)
    text = manifest.read_text()
    assert "# Keep this hand-written comment." in text
    assert read_draft(record)[0].inner_life == "Collects brass compasses."
