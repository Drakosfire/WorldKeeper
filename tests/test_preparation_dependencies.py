"""Preparation can ask for exactly the durable IDs named by one change."""

from dataclasses import replace

import pytest

import test_dungeonmind_vnext_prepare_boundary as native
import test_wk3_prepare_world_change as wk
from worldkeeper.application.authority import AuthorityIntegrityFailure
from worldkeeper.application.contracts import (
    CreateFact,
    CreateObject,
    CreateRelationship,
    DurableObjectRef,
    LiteralFactValue,
    UseExisting,
)
from worldkeeper.application.preparation import InvalidWorldChange
from worldkeeper.integrations.dungeonmind.vnext_prepare import DungeonMindVNextPreparationAuthority


class Selected(wk.FakeAuthority):
    def read_current_space(self, space_id):
        raise AssertionError("unexpected full-space read")

    def read_change_dependencies(self, space_id, *, entity_ids, evidence_ref_ids):
        self.reads += 1
        self.selection = space_id, entity_ids, evidence_ref_ids
        return self.witness


def test_local_handles_stay_local_and_sealed_plan_matches_full_witness():
    selected = Selected()
    intent = wk.canonical_intent()
    limited = wk.preparer(authority=selected)[0].prepare_change(intent)
    complete = wk.preparer()[0].prepare_change(intent)
    assert limited == complete
    assert selected.reads == 1
    assert selected.selection == ("space:lab", frozenset({"ent:castle"}), frozenset({"ev:lab"}))


def test_union_of_existing_subjects_relationship_endpoints_and_fact_evidence():
    selected = Selected()
    fact = CreateFact("new", "lab:title", LiteralFactValue("Scout"), wk.metadata(("ev:new",)))
    operations = (
        CreateObject("actor", facts=(fact,)),
        UseExisting(
            "ent:subject",
            facts=(replace(fact, client_op_id="other", metadata=wk.metadata(("ev:old",))),),
        ),
        CreateRelationship(
            "edge",
            DurableObjectRef("ent:castle"),
            "lab:located_at",
            DurableObjectRef("ent:target"),
            wk.metadata(),
        ),
    )
    intent = replace(wk.canonical_intent(), operations=operations)
    with pytest.raises(InvalidWorldChange, match="durable_endpoint_absent"):
        wk.preparer(authority=selected)[0].prepare_change(intent)
    assert selected.selection == (
        "space:lab",
        frozenset({"ent:subject", "ent:castle", "ent:target"}),
        frozenset({"ev:new", "ev:old", "ev:lab"}),
    )


@pytest.mark.parametrize("field", ["durable_entity_ids", "evidence_witnesses"])
def test_request_cannot_be_widened_or_retried_against_a_broader_read(field):
    witness = wk.authority_witness()
    duplicated = replace(witness, **{field: getattr(witness, field) * 2})
    with pytest.raises(AuthorityIntegrityFailure):
        wk.preparer(authority=Selected(duplicated))[0].prepare_change(wk.canonical_intent())


def test_empty_request_cannot_return_all_dependencies():
    intent = replace(wk.canonical_intent(), operations=(CreateObject("actor"),))
    with pytest.raises(AuthorityIntegrityFailure):
        wk.preparer(authority=Selected())[0].prepare_change(intent)


def test_missing_evidence_and_absent_head_fail_closed():
    selected = Selected(replace(wk.authority_witness(), evidence_witnesses=()))
    service = wk.preparer(authority=selected)[0]
    with pytest.raises(InvalidWorldChange, match="evidence_ref_absent"):
        service.prepare_change(wk.canonical_intent())
    selected.witness = None
    with pytest.raises(InvalidWorldChange, match="missing_current_head"):
        service.prepare_change(wk.canonical_intent())


@pytest.mark.parametrize(
    "schema", [native.NATIVE_VNEXT_GRAPH_SCHEMA, native.NATIVE_AUDIENCE_GRAPH_SCHEMA]
)
def test_snapshot_projection_keeps_the_same_parent_and_distinguishes_empty_selection(schema):
    reader = DungeonMindVNextPreparationAuthority(native.repository(schema))
    full = reader.read_current_space("space:lab")
    assert full is not None and full.evidence_witnesses and full.durable_entity_ids
    assert reader.read_change_dependencies(
        "space:lab", entity_ids=frozenset(), evidence_ref_ids=frozenset()
    ) == replace(full, durable_entity_ids=(), evidence_witnesses=())
    assert reader.read_change_dependencies(
        "space:lab",
        entity_ids=frozenset({"ent:castle", "ent:absent"}),
        evidence_ref_ids=frozenset({"ev:absent"}),
    ) == replace(full, evidence_witnesses=())


def test_invalid_evidence_key_preserves_refusal_without_requesting_it():
    selected = Selected(replace(wk.authority_witness(), evidence_witnesses=()))
    intent = wk.canonical_intent()
    obj, rel = intent.operations
    invalid = replace(intent, operations=(obj, replace(rel, metadata=wk.metadata((" ",)))))
    with pytest.raises(InvalidWorldChange, match="blank_evidence_ref_id"):
        wk.preparer(authority=selected)[0].prepare_change(invalid)
    assert selected.selection[2] == frozenset()


def test_snapshot_selection_honors_host_preview_and_endpoint_restrictions():
    class Preview(DungeonMindVNextPreparationAuthority):
        calls = 0

        def read_current_space(self, space_id):
            self.calls += 1
            parent = super().read_current_space(space_id)
            preview = replace(parent.evidence_witnesses[0], evidence_ref_id="ev:preview")
            return replace(
                parent,
                durable_entity_ids=(),
                evidence_witnesses=(*parent.evidence_witnesses, preview),
            )

    reader = Preview(native.repository(native.NATIVE_VNEXT_GRAPH_SCHEMA))
    selected = reader.read_change_dependencies(
        "space:lab",
        entity_ids=frozenset({"ent:castle"}),
        evidence_ref_ids=frozenset({"ev:preview"}),
    )
    assert reader.calls == 1
    assert selected.durable_entity_ids == ()
    assert [item.evidence_ref_id for item in selected.evidence_witnesses] == ["ev:preview"]


def test_snapshot_selection_cannot_bypass_host_refusal():
    class Denied(DungeonMindVNextPreparationAuthority):
        def read_current_space(self, space_id):
            return None

    reader = Denied(native.repository(native.NATIVE_VNEXT_GRAPH_SCHEMA))
    assert (
        reader.read_change_dependencies(
            "space:lab", entity_ids=frozenset({"ent:castle"}), evidence_ref_ids=frozenset()
        )
        is None
    )
