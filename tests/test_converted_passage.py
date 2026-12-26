"""Bind an original admission without interpreting it as a v2 source command."""

from dataclasses import asdict, replace
from types import SimpleNamespace

import pytest
from dungeonmind.application.vnext.converted_passage import (
    ConvertedExtensionIntent,
    ConvertedPassageIntent,
)
from dungeonmind.contracts.vnext.knowledge import KnowledgeRevision
from dungeonmind.domain.canonical import canonical_sha256

import test_wk3_prepare_world_change as wk
from test_record_commit import _authority
from test_record_commit import record_driver as record_driver
from test_record_preparation import selection
from worldkeeper.application.authority import AuthorityIntegrityFailure
from worldkeeper.application.commit import PreparedChangeIntegrityFailure
from worldkeeper.application.contracts import ConvertedExtensionProof, ConvertedPassageProof
from worldkeeper.integrations.dungeonmind.record_prepare import (
    DungeonMindRecordPreparationAuthority,
)
from worldkeeper.integrations.dungeonmind.vnext_prepare import (
    compile_prepared_change_to_dungeonmind,
)


def _selected(converted_parent):
    selected = selection()
    parent = selected.parent
    if converted_parent:
        parent = KnowledgeRevision(
            space_id=parent.space_id,
            revision_id="rev:converted",
            graph_payload_sha256="f" * 64,
            operation_ids=["legacy"],
            graph_schema=parent.graph_schema,
            created_at=wk.NOW,
            domain_contract_ref=parent.domain_contract_ref,
            semantic_profile_ref=parent.semantic_profile_ref,
        )
    selected.parent = parent
    ref = selected.dependencies.evidence[0].model_copy(
        update={"can_highlight_span": True, "source_span_ref_id": "span:original"}
    )
    selected.dependencies = replace(
        selected.dependencies,
        lookup=replace(selected.dependencies.lookup, revision_id=parent.revision_id),
        evidence=(ref,),
    )
    selected.source_intent = ConvertedPassageIntent(
        parent.space_id,
        "admit:original",
        parent.revision_id,
        canonical_sha256(parent.model_dump(mode="json")),
        "a" * 64,
        ref.evidence_ref_id,
        canonical_sha256(ref.model_dump(mode="json")),
        4,
    )
    return selected


def _prepare(selected):
    authority = DungeonMindRecordPreparationAuthority(
        lambda **kwargs: selected, selected.parent.revision_id, selected.source_intent
    )
    return wk.preparer(authority=authority)[0].prepare_change(wk.canonical_intent())


@pytest.mark.parametrize("converted_parent", [True, False])
def test_converted_passage_binds_original_command(converted_parent, record_driver):
    selected = _selected(converted_parent)
    prepared = _prepare(selected)
    proof = prepared.record_parent
    assert prepared.parent_graph_payload_sha256 is None
    assert isinstance(proof, ConvertedPassageProof)
    assert asdict(proof) == asdict(selected.source_intent)
    fields = dict(
        space_id=proof.space_id,
        revision_id=proof.parent_revision_id,
        admission_id=proof.publication_id,
        evidence_ref_id=proof.evidence_ref_id,
        source_epoch=proof.source_epoch,
        source_artifact_id="art:lab",
        source_revision_id="srcrev:lab",
    )
    passage = record_driver(selection=SimpleNamespace(**fields))
    command = replace(_authority(), source=passage)._command(prepared)
    assert command.source is passage
    assert command.source_intent == selected.source_intent
    assert command.expected_parent_header_sha256 is None
    with pytest.raises(PreparedChangeIntegrityFailure):
        _authority()._command(prepared)
    passage.selection.source_epoch += 1
    with pytest.raises(PreparedChangeIntegrityFailure):
        replace(_authority(), source=passage)._command(prepared)
    for change in (
        dict(admission_sha256="b" * 64),
        dict(evidence_sha256="c" * 64),
        dict(parent_envelope_sha256="d" * 64),
        dict(source_epoch=5),
        dict(publication_id="other"),
    ):
        altered = replace(prepared, record_parent=replace(proof, **change))
        with pytest.raises(ValueError, match="digest mismatch"):
            compile_prepared_change_to_dungeonmind(altered)


@pytest.mark.parametrize(
    "change",
    [
        dict(parent_revision_id="other"),
        dict(parent_envelope_sha256="e" * 64),
        dict(evidence_ref_id="other"),
        dict(evidence_sha256="b" * 64),
        dict(source_epoch=True),
    ],
)
def test_converted_selection_refuses_changed_inputs(change):
    selected = _selected(True)
    selected.source_intent = replace(selected.source_intent, **change)
    with pytest.raises(AuthorityIntegrityFailure):
        _prepare(selected)


@pytest.mark.parametrize("converted_parent", [True, False])
def test_extension_identity_cannot_be_added_removed_or_changed(converted_parent, record_driver):
    selected = _selected(converted_parent)
    prior = _prepare(selected)
    selected.source_intent = ConvertedExtensionIntent(
        **asdict(selected.source_intent),
        extension_id="ext:another",
        extension_sha256="e" * 64,
    )
    prepared = _prepare(selected)
    proof = prepared.record_parent
    assert isinstance(proof, ConvertedExtensionProof)
    assert asdict(proof) == asdict(selected.source_intent)
    fields = dict(
        space_id=proof.space_id,
        revision_id=proof.parent_revision_id,
        admission_id=proof.publication_id,
        extension_id=proof.extension_id,
        evidence_ref_id=proof.evidence_ref_id,
        source_epoch=proof.source_epoch,
        source_artifact_id="art:lab",
        source_revision_id="srcrev:lab",
    )
    passage = record_driver(selection=SimpleNamespace(**fields))
    authority = replace(_authority(), source=passage)
    assert authority._command(prepared).source_intent == selected.source_intent
    with pytest.raises(PreparedChangeIntegrityFailure):
        authority._command(prior)
    passage.selection.extension_id = "ext:other"
    with pytest.raises(PreparedChangeIntegrityFailure):
        authority._command(prepared)
    del passage.selection.extension_id
    with pytest.raises(PreparedChangeIntegrityFailure):
        authority._command(prepared)
    for altered in (
        prior.record_parent,
        replace(proof, extension_id="ext:other"),
        replace(proof, extension_sha256="0" * 64),
        replace(proof, admission_sha256="0" * 64),
    ):
        with pytest.raises(ValueError, match="digest mismatch"):
            compile_prepared_change_to_dungeonmind(replace(prepared, record_parent=altered))


@pytest.mark.parametrize(
    "change",
    [
        dict(extension_id=""),
        dict(extension_id="admit:original"),
        dict(extension_sha256="bad"),
        dict(source_epoch=True),
    ],
)
def test_invalid_extension_selection_refused(change):
    selected = _selected(True)
    fields = dict(
        **asdict(selected.source_intent), extension_id="ext:one", extension_sha256="e" * 64
    )
    selected.source_intent = ConvertedExtensionIntent(**(fields | change))
    with pytest.raises(AuthorityIntegrityFailure):
        _prepare(selected)
