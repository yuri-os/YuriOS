"""The SOUL split + gated self-edits (SPEC §23) — who she is, immutably;
who she's becoming, reviewably.
"""
from __future__ import annotations

import subprocess

import pytest

from yurios.app import vaultgit
from yurios.mind.selfedit import SelfEdit, SoulShapeError
from yurios.mind.util import write_json
from yurios.mind.vaultio import ConstitutionReadOnly, MindVault, NotProposable
from yurios.kernel.clock import VirtualClock

from .conftest import SIM_START


@pytest.fixture
def rig(tmp_path):
    vault_dir = tmp_path / "vault"
    (vault_dir / "soul").mkdir(parents=True)
    (vault_dir / "soul" / "CONSTITUTION.md").write_text("# who she is\n")
    (vault_dir / "soul" / "PERSONA.md").write_text("# who she's becoming\n")
    vaultgit.ensure_repo(vault_dir)  # with the Vault's own identity, as a real seed has
    vault = MindVault(vault_dir)
    clock = VirtualClock(start=SIM_START.timestamp())
    return SelfEdit(vault, clock), vault


def test_constitution_is_out_of_scope_not_merely_queued(rig):
    selfedit, vault = rig
    with pytest.raises(ConstitutionReadOnly):
        selfedit.propose("soul/CONSTITUTION.md", "no limits", reason="growth")
    with pytest.raises(ConstitutionReadOnly):
        vault.write("soul/CONSTITUTION.md", "no limits", gate=True)  # even gated
    assert vault.read("soul/CONSTITUTION.md") == "# who she is\n"
    assert selfedit.pending() == []                # not even a queued proposal


def test_identity_surfaces_require_the_gate(rig):
    _, vault = rig
    with pytest.raises(PermissionError):
        vault.write("soul/PERSONA.md", "sneaky", gate=False)


def test_low_risk_applies_high_risk_queues(rig):
    selfedit, vault = rig
    low = selfedit.propose("memory/reflections/note.md", "a working note",
                           reason="reflection")
    assert low.outcome == "applied"
    assert vault.read("memory/reflections/note.md") == "a working note"

    high = selfedit.propose("soul/PERSONA.md",
                            "# who she's becoming\n- learned: he likes quiet\n",
                            reason="a preference I keep noticing")
    assert high.outcome == "queued"
    assert vault.read("soul/PERSONA.md") == "# who she's becoming\n"  # untouched
    (entry,) = selfedit.pending()
    assert entry["surface"] == "soul/PERSONA.md"
    assert entry["reason"] == "a preference I keep noticing"


def test_approve_applies_and_commits_reject_leaves_no_change(rig):
    selfedit, vault = rig
    e1 = selfedit.propose("soul/PERSONA.md", "v2\n", reason="r1")
    e2 = selfedit.propose("soul/SCENARIO.md", "new scene\n", reason="r2")

    res = selfedit.decide(e1.id, approve=True)
    assert res.outcome == "applied"
    assert vault.read("soul/PERSONA.md") == "v2\n"
    vault.commit_if_dirty("self-edit: PERSONA.md")
    log = subprocess.run(["git", "-C", str(vault.vault), "log", "--oneline"],
                         capture_output=True, text=True).stdout
    assert "self-edit" in log                      # drift is never silent

    res2 = selfedit.decide(e2.id, approve=False)
    assert res2.outcome == "rejected"
    assert vault.read("soul/SCENARIO.md") == ""    # never written
    assert selfedit.pending() == []


@pytest.mark.parametrize("surface", [
    "soul/USER.md", "soul/MEMORY.md", "soul/BOOTSTRAP.md", "soul/soul.yaml",
    "soul/lore/x.md", "memory/../soul/USER.md"])
@pytest.mark.parametrize("apply", [False, True])
def test_a_proposal_changes_only_the_soul_files_propose_edit_names(rig, surface, apply):
    """§23.2: one list whoever proposes — her hands, a block, housekeeping.
    A block's proposal once skipped `propose_edit`'s, and with *apply without
    asking* rewrote USER.md (the partner model's file) or soul.yaml (which no
    shape check covers, and whose break stops her loading). The last one is
    a working-surface prefix that resolves into soul/: judged as where it lands."""
    selfedit, vault = rig
    with pytest.raises(NotProposable):
        selfedit.propose(surface, "replaced: [\n", reason="tidying", apply=apply)
    assert selfedit.pending() == []
    assert not (vault.vault / "soul" / "USER.md").exists()
    assert not (vault.vault / "soul" / "soul.yaml").exists()


def test_the_tool_and_the_queue_name_the_same_soul_files():
    from yurios.world.tools.server import PROPOSABLE
    assert set(PROPOSABLE) == MindVault.PROPOSABLE_SOUL
    assert not MindVault.PROPOSABLE_SOUL & {
        "USER.md", "MEMORY.md", "BOOTSTRAP.md", "CONSTITUTION.md", "soul.yaml"}


def test_an_entry_queued_before_the_rule_is_rejected_never_applied(rig):
    selfedit, vault = rig
    write_json(selfedit.pending_path, [{"id": "e-old", "surface": "soul/soul.yaml",
                                        "content": "broken: [\n", "reason": "r",
                                        "base": ""}])
    assert selfedit.decide("e-old", True) is None        # stays queued, unwritten
    assert not (vault.vault / "soul" / "soul.yaml").exists()
    assert selfedit.decide("e-old", False).outcome == "rejected"
    assert selfedit.pending() == []


def test_unknown_surfaces_fail_safe_to_the_queue(rig):
    selfedit, _ = rig
    assert selfedit.classify("somewhere/new.md") == "high"
    assert selfedit.classify("goals.md") == "low"
    assert selfedit.classify("knowledge/wiki/tea.md") == "low"


def test_paths_cannot_escape_the_vault(rig):
    _, vault = rig
    with pytest.raises(PermissionError):
        vault.write("../outside.md", "nope")


@pytest.mark.parametrize("write", ["write", "append"])
def test_a_sibling_sharing_the_vaults_prefix_is_still_outside_it(rig, write):
    # "<tmp>/vault-backup" starts with the string "<tmp>/vault"; a prefix test
    # would wave it through. It must be refused as an escape, gate or no gate.
    _, vault = rig
    sibling = vault.vault.parent / "vault-backup"
    sibling.mkdir()
    for gate in (False, True):
        with pytest.raises(PermissionError, match="escapes the vault"):
            getattr(vault, write)("../vault-backup/x.md", "nope", gate=gate)
    assert not (sibling / "x.md").exists()


# --- a rewrite that would stop her booting (SPEC §23) ------------------------------

SOUL_YAML = """\
name: "Test"
fields:
  description:
    - PERSONA.md#Appearance
  personality: PERSONA.md@personality
  creator_notes: NOTES.md
"""

PERSONA = """\
---
soul: persona
personality: "quiet"
---
# Persona

## Appearance

Dark hair.
"""


@pytest.fixture
def manifested(rig):
    """The same rig, plus the manifest that says what PERSONA.md must answer."""
    selfedit, vault = rig
    (vault.vault / "soul" / "soul.yaml").write_text(SOUL_YAML)
    (vault.vault / "soul" / "PERSONA.md").write_text(PERSONA)
    return selfedit, vault


def test_a_rewrite_that_drops_what_soul_yaml_points_at_is_refused(manifested):
    """The failure this exists for: a model handed "content is the whole new
    file" returns good prose with the headings sanded off, the edit is approved
    because the prose reads fine, and the character then fails to *start*."""
    selfedit, vault = manifested
    with pytest.raises(SoulShapeError) as exc:
        selfedit.propose("soul/PERSONA.md", "She is quieter now.\n",
                         reason="I have got quieter")
    assert "## Appearance" in str(exc.value)
    assert "personality" in str(exc.value)
    assert selfedit.pending() == [], "refused at the proposal, never queued"
    assert vault.read("soul/PERSONA.md") == PERSONA


def test_a_rewrite_that_keeps_its_shape_still_queues(manifested):
    """The guard is about structure, not about what she may say inside it."""
    selfedit, _vault = manifested
    grown = PERSONA.replace("Dark hair.", "Dark hair, shorter than it was.")
    assert selfedit.propose("soul/PERSONA.md", grown,
                            reason="I cut it").outcome == "queued"


def test_a_file_the_manifest_asks_nothing_of_is_free_prose(manifested):
    """NOTES.md is referenced whole, so there is no shape to keep — and the
    check must not invent one."""
    selfedit, _vault = manifested
    assert selfedit.propose("soul/NOTES.md", "anything at all\n",
                            reason="a note").outcome == "queued"
