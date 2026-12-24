"""Seal record preparation without reinterpreting a legacy full-graph digest."""

from dataclasses import replace

import pytest

import test_wk3_prepare_world_change as wk
from worldkeeper.application.commit import PreparedChangeIntegrityFailure
from worldkeeper.application.contracts import RecordParentProof
from worldkeeper.application.preparation import InvalidWorldChange
from worldkeeper.integrations.dungeonmind.vnext_commit import DungeonMindVNextCommitAuthority
from worldkeeper.integrations.dungeonmind.vnext_prepare import (
    compile_prepared_change_to_dungeonmind,
)

PROOF = RecordParentProof("1" * 64, "admission:one", "2" * 64, "3" * 64)


def _prepare(**changes):
    witness = replace(wk.authority_witness(), **changes)
    return wk.preparer(authority=wk.FakeAuthority(witness))[0].prepare_change(wk.canonical_intent())


def test_snapshot_keeps_original_digest_record_preparation_has_distinct_seal():
    original = _prepare()
    assert (
        original.compiled_plan_digest
        == "99f27b80998efc659eab4f691955314460195355267508ebc0f30879ed1b0115"
    )
    prepared = _prepare(graph_payload_sha256=None, record_parent=PROOF)
    assert prepared.parent_graph_payload_sha256 is None
    assert prepared.compiled_plan_digest != original.compiled_plan_digest
    plan = compile_prepared_change_to_dungeonmind(prepared)
    assert plan.record_parent == PROOF
    assert plan.record_evidence == prepared.evidence_witnesses
    assert (
        plan.prospective_contribution
        == compile_prepared_change_to_dungeonmind(original).prospective_contribution
    )


@pytest.mark.parametrize(
    "field,value",
    [
        ("header_sha256", "4" * 64),
        ("source_header_sha256", "4" * 64),
        ("source_publication_id", "other"),
        ("source_command_sha256", "4" * 64),
    ],
)
def test_source_and_header_cannot_be_substituted_after_review(field, value):
    prepared = _prepare(graph_payload_sha256=None, record_parent=PROOF)
    changed = replace(PROOF, **{field: value})
    with pytest.raises(ValueError, match="digest mismatch"):
        compile_prepared_change_to_dungeonmind(replace(prepared, record_parent=changed))
    with pytest.raises(ValueError, match="invalid record"):
        replace(PROOF, **{field: " "})


def test_reviewed_evidence_is_sealed_and_snapshot_committer_cannot_dispatch_records():
    prepared = _prepare(graph_payload_sha256=None, record_parent=PROOF)
    changed = replace(prepared.evidence_witnesses[0], source_revision_id="other")
    with pytest.raises(ValueError, match="digest mismatch"):
        compile_prepared_change_to_dungeonmind(replace(prepared, evidence_witnesses=(changed,)))
    with pytest.raises(PreparedChangeIntegrityFailure, match="record verification"):
        DungeonMindVNextCommitAuthority(object()).commit_and_verify(prepared)


def test_refuse_missing_mixed_or_downgraded_parent_proof():
    with pytest.raises(InvalidWorldChange):
        _prepare(graph_payload_sha256=None)
    with pytest.raises(InvalidWorldChange):
        _prepare(record_parent=PROOF)
    prepared = _prepare(graph_payload_sha256=None, record_parent=PROOF)
    with pytest.raises(ValueError, match="digest mismatch"):
        compile_prepared_change_to_dungeonmind(
            replace(prepared, record_parent=None, parent_graph_payload_sha256=PROOF.header_sha256)
        )
