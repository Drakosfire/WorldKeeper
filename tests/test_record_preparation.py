"""Verify the exact selection and its sealed proof without requiring a database driver."""

from dataclasses import asdict, replace
from types import SimpleNamespace

import pytest
from dungeonmind.application.vnext.record_add import AddDependencies, AddLookup
from dungeonmind.application.vnext.record_publication import RecordPublicationIntent
from dungeonmind.application.vnext.record_revision import RecordRevision
from dungeonmind.contracts.semantic_profile import SemanticProfileRef
from dungeonmind.contracts.vnext.domain import DomainContractRef
from dungeonmind.contracts.vnext.source import EvidenceRefV3
from dungeonmind.domain.errors import PersistenceUnavailableError

import test_wk3_prepare_world_change as wk
from worldkeeper.application.authority import AuthorityIntegrityFailure, AuthorityUnavailable
from worldkeeper.application.preparation import InvalidWorldChange
from worldkeeper.integrations.dungeonmind.record_prepare import (
    DungeonMindRecordPreparationAuthority,
)


def selection():
    witness = wk.authority_witness()
    domain, profile = witness.domain_contract_ref, witness.semantic_profile_ref
    parent = RecordRevision(
        space_id=witness.space_id,
        parent_revision_id="rev:previous",
        operation_ids=("admit",),
        created_at=wk.NOW,
        graph_schema="fixture",
        migration_origin_ref=None,
        domain_contract_ref=DomainContractRef(
            domain_id=domain.authority_id,
            domain_revision=domain.revision,
            descriptor_sha256=domain.descriptor_sha256,
        ),
        semantic_profile_ref=SemanticProfileRef(
            profile_id=profile.authority_id,
            profile_revision=profile.revision,
            descriptor_sha256=profile.descriptor_sha256,
        ),
        command_sha256="1" * 64,
        change_sha256="2" * 64,
        opened=1,
        closed=0,
    )
    lookup = AddLookup(
        witness.space_id,
        parent.revision_id,
        frozenset({"ent:castle"}),
        frozenset(),
        frozenset({"ev:lab"}),
    )
    evidence = EvidenceRefV3(
        **asdict(witness.evidence_witnesses[0]), can_open_source=True, can_highlight_span=False
    )
    return SimpleNamespace(
        parent=parent,
        source_intent=RecordPublicationIntent.from_plan("admit", parent),
        dependencies=AddDependencies(lookup, lookup.entity_ids, frozenset(), (evidence,)),
    )


def test_selected_semantics_match_snapshot_with_independent_proof():
    selected = selection()
    reads = []

    def read(**kwargs):
        reads.append(kwargs)
        return selected

    authority = DungeonMindRecordPreparationAuthority(
        read, selected.parent.revision_id, selected.source_intent
    )
    prepared = wk.preparer(authority=authority)[0].prepare_change(wk.canonical_intent())
    assert reads == [
        dict(
            space_id="space:lab",
            expected_parent_revision_id=selected.parent.revision_id,
            entity_ids=frozenset({"ent:castle"}),
            evidence_ref_ids=frozenset({"ev:lab"}),
            source_intent=selected.source_intent,
        )
    ]
    assert prepared.record_parent.header_sha256 == selected.parent.header_sha256
    assert prepared.record_parent.source_header_sha256 == selected.source_intent.header_sha256
    assert (
        prepared.evidence_witnesses
        == wk.preparer()[0].prepare_change(wk.canonical_intent()).evidence_witnesses
    )


@pytest.mark.parametrize(
    "case", ["parent", "source", "lookup", "extra", "duplicate", "missing", "denied", "offline"]
)
def test_failed_selection_cannot_fall_back_to_a_graph_read(case):
    selected = selection()

    def read(**kwargs):
        if case == "denied":
            raise PermissionError
        if case == "offline":
            raise PersistenceUnavailableError("unavailable")
        deps = selected.dependencies
        if case == "parent":
            selected.parent = selected.parent.model_copy(update={"space_id": "other"})
        if case == "source":
            selected.source_intent = replace(selected.source_intent, publication_id="other")
        if case == "lookup":
            selected.dependencies = replace(
                deps, lookup=replace(deps.lookup, entity_ids=frozenset())
            )
        if case == "extra":
            selected.dependencies = replace(deps, entity_ids=deps.entity_ids | {"other"})
        if case == "duplicate":
            selected.dependencies = replace(deps, evidence=deps.evidence * 2)
        if case == "missing":
            selected.dependencies = replace(deps, evidence=())
        return selected

    authority = DungeonMindRecordPreparationAuthority(
        read, selected.parent.revision_id, selected.source_intent
    )
    error = {"missing": InvalidWorldChange, "offline": AuthorityUnavailable}.get(
        case, AuthorityIntegrityFailure
    )
    with pytest.raises(error):
        wk.preparer(authority=authority)[0].prepare_change(wk.canonical_intent())
