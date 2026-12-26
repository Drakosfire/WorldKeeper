"""Only an exact PDF selection can reach the mixed-support writer."""

from dataclasses import asdict, replace
from hashlib import sha256
from types import SimpleNamespace

import pytest
from dungeonmind.application.vnext.record_document import PdfPassageIntent
from dungeonmind.domain.canonical import canonical_sha256

import test_wk3_prepare_world_change as wk
from test_converted_passage import _selected
from test_record_commit import _authority
from test_record_commit import record_driver as record_driver
from worldkeeper.application.authority import AuthorityIntegrityFailure
from worldkeeper.application.commit import PreparedChangeIntegrityFailure
from worldkeeper.application.contracts import PdfPassageProof
from worldkeeper.integrations.dungeonmind.record_prepare import (
    DungeonMindRecordPreparationAuthority,
)


def _selection(converted, mixed):
    selected = _selected(converted)
    (text,) = selected.dependencies.evidence
    locator = '{"page":1}'
    region = text.model_copy(
        update={
            "evidence_ref_id": "pdf-region:" + sha256(locator.encode()).hexdigest(),
            "source_artifact_id": "art:pdf",
            "source_revision_id": "rev:pdf",
            "source_locator": locator,
            "source_span_ref_id": None,
        }
    )
    evidence = (region, text) if mixed else (region,)
    hashes = {e.evidence_ref_id: canonical_sha256(e.model_dump(mode="json")) for e in evidence}
    selected.dependencies = replace(
        selected.dependencies,
        evidence=evidence,
        lookup=replace(selected.dependencies.lookup, evidence_ids=frozenset(hashes)),
    )
    original = selected.source_intent
    selected.source_intent = PdfPassageIntent(
        original.space_id,
        original.parent_revision_id,
        original.parent_envelope_sha256,
        "1" * 64,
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
    keys = tuple(sorted(selected.dependencies.lookup.evidence_ids))
    link = replace(link, metadata=wk.metadata(keys))
    return wk.preparer(authority=authority)[0].prepare_change(
        replace(intent, operations=(create, link))
    )


@pytest.mark.parametrize("converted", [True, False])
@pytest.mark.parametrize("mixed", [True, False])
def test_pdf_evidence_bound_through_commit(record_driver, converted, mixed):
    from dungeonmind.infrastructure.postgres.record_pdf_support import RecordPdfUse

    selected = _selection(converted, mixed)
    region, *text = selected.dependencies.evidence
    prepared = _prepare(selected)
    proof = prepared.record_parent
    assert isinstance(proof, PdfPassageProof) and asdict(proof) == asdict(selected.source_intent)
    choice = SimpleNamespace(
        space_id=proof.space_id,
        revision_id=proof.parent_revision_id,
        source_epoch=proof.source_epoch,
        locators=(region.source_locator,),
        passages=tuple(text),
    )
    source = RecordPdfUse(selection=choice)
    authority = replace(_authority(), source=source)
    command = authority._command(prepared)
    assert command.source_intent == selected.source_intent
    assert command.expected_parent_header_sha256 is None
    with pytest.raises(PreparedChangeIntegrityFailure):
        _authority()._command(prepared)
    for field, value in (
        ("locators", ("other",)),
        ("source_epoch", choice.source_epoch + 1),
        ("passages", () if mixed else (region,)),
    ):
        changed = SimpleNamespace(**(vars(choice) | {field: value}))
        with pytest.raises(PreparedChangeIntegrityFailure):
            replace(authority, source=RecordPdfUse(selection=changed))._command(prepared)
    with pytest.raises(PreparedChangeIntegrityFailure):
        authority._command(
            replace(prepared, record_parent=replace(proof, selection_sha256="f" * 64))
        )


def test_reject_resealed_locator_substitution():
    selected = _selection(False, False)
    (region,) = selected.dependencies.evidence
    region.source_locator = '{"page":2}'
    digest = canonical_sha256(
        {region.evidence_ref_id: canonical_sha256(region.model_dump(mode="json"))}
    )
    selected.source_intent = replace(selected.source_intent, evidence_sha256=digest)
    with pytest.raises(AuthorityIntegrityFailure):
        _prepare(selected)
