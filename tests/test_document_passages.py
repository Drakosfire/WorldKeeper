"""Document support remains one reviewed selection through prepare and confirm."""

from dataclasses import asdict, replace
from types import SimpleNamespace

import pytest
from dungeonmind.application.vnext.record_document import DocumentPassageIntent
from dungeonmind.domain.canonical import canonical_sha256

import test_wk3_prepare_world_change as wk
from test_converted_passage import _selected
from test_record_commit import _authority
from test_record_commit import record_driver as record_driver
from worldkeeper.application.authority import AuthorityIntegrityFailure
from worldkeeper.application.commit import PreparedChangeIntegrityFailure
from worldkeeper.application.contracts import DocumentPassageProof
from worldkeeper.integrations.dungeonmind.record_prepare import (
    DungeonMindRecordPreparationAuthority,
)


def _document(converted, **changes):
    selected = _selected(converted)
    (first,) = selected.dependencies.evidence
    second = first.model_copy(
        update={"evidence_ref_id": "ev:second", "source_span_ref_id": "span:second", **changes}
    )
    hashes = {
        e.evidence_ref_id: canonical_sha256(e.model_dump(mode="json")) for e in (first, second)
    }
    selected.dependencies = replace(
        selected.dependencies,
        evidence=(first, second),
        lookup=replace(selected.dependencies.lookup, evidence_ids=frozenset(hashes)),
    )
    original = selected.source_intent
    selected.source_intent = DocumentPassageIntent(
        original.space_id,
        original.parent_revision_id,
        original.parent_envelope_sha256,
        original.publication_id,
        original.admission_sha256,
        original.source_epoch,
        canonical_sha256(hashes),
    )
    return selected


def _prepare(selected):
    authority = DungeonMindRecordPreparationAuthority(
        lambda **kwargs: selected, selected.parent.revision_id, selected.source_intent
    )
    intent = wk.canonical_intent()
    create, link = intent.operations
    link = replace(link, metadata=wk.metadata(("ev:lab", "ev:second")))
    return wk.preparer(authority=authority)[0].prepare_change(
        replace(intent, operations=(create, link))
    )


@pytest.mark.parametrize("converted", [True, False])
def test_document_review_binds_exact_evidence(converted, record_driver):
    from dungeonmind.infrastructure.postgres.record_document import RecordDocumentUse

    selected = _document(converted)
    prepared = _prepare(selected)
    proof = prepared.record_parent
    assert isinstance(proof, DocumentPassageProof)
    assert asdict(proof) == asdict(selected.source_intent)
    assert prepared.parent_graph_payload_sha256 is None
    source = RecordDocumentUse(
        selection=SimpleNamespace(
            space_id=proof.space_id,
            revision_id=proof.parent_revision_id,
            admission_id=proof.admission_id,
            source_epoch=proof.source_epoch,
            source_artifact_id="art:lab",
            source_revision_id="srcrev:lab",
        ),
        evidence_ref_ids=frozenset({"ev:lab", "ev:second"}),
        companions=(),
    )
    authority = replace(_authority(), source=source)
    command = authority._command(prepared)
    assert command.source_intent == selected.source_intent
    assert command.expected_parent_header_sha256 is None
    with pytest.raises(PreparedChangeIntegrityFailure):
        _authority()._command(prepared)
    with pytest.raises(PreparedChangeIntegrityFailure):
        authority._command(
            replace(prepared, record_parent=replace(proof, source_epoch=proof.source_epoch + 1))
        )
    source.evidence_ref_ids = frozenset({"ev:lab"})
    with pytest.raises(PreparedChangeIntegrityFailure):
        authority._command(prepared)


@pytest.mark.parametrize("field", ["evidence_sha256", "parent_envelope_sha256"])
def test_changed_document_rejected_at_preparation(field):
    selected = _document(False)
    selected.source_intent = replace(selected.source_intent, **{field: "f" * 64})
    with pytest.raises(AuthorityIntegrityFailure):
        _prepare(selected)


def test_companion_witnesses_must_belong_to_reviewed_revisions(record_driver):
    from dungeonmind.infrastructure.postgres.record_document import RecordDocumentUse

    selected = _document(False, source_artifact_id="art:other", source_revision_id="srcrev:other")
    prepared = _prepare(selected)
    proof = prepared.record_parent
    primary = SimpleNamespace(
        space_id=proof.space_id,
        revision_id=proof.parent_revision_id,
        admission_id=proof.admission_id,
        source_epoch=proof.source_epoch,
        source_artifact_id="art:lab",
        source_revision_id="srcrev:lab",
    )
    sibling = SimpleNamespace(
        **{
            **vars(primary),
            "admission_id": "admission:other",
            "source_artifact_id": "art:other",
            "source_revision_id": "srcrev:other",
        }
    )
    other = frozenset({"ev:second"})
    source = RecordDocumentUse(
        selection=primary,
        evidence_ref_ids=other | {"ev:lab"},
        companions=((sibling, other),),
    )
    authority = replace(_authority(), source=source)
    command = authority._command(prepared)
    assert command.source_intent == selected.source_intent
    assert command.source is source
    for invalid in ((), ((sibling, frozenset({"ev:lab"})),), ((sibling, other),) * 2):
        source.companions = invalid
        with pytest.raises(PreparedChangeIntegrityFailure):
            authority._command(prepared)
    source.companions = ((sibling, other),)
    sibling.source_epoch += 1
    with pytest.raises(PreparedChangeIntegrityFailure):
        authority._command(prepared)


def test_two_revisions_of_one_artifact_do_not_count_as_two_documents():
    with pytest.raises(AuthorityIntegrityFailure):
        _prepare(_document(False, source_revision_id="srcrev:other"))
