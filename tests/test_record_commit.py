"""Distinguish lost dispatch replies, unavailable verification and conflicting readback."""

from dataclasses import replace

import pytest
from dungeonmind.application.vnext.errors import (
    KnowledgePublicationIdempotencyConflictError,
    KnowledgeStaleParentRevisionError,
)
from dungeonmind.application.vnext.record_add import RecordLinkAdmissionDenied
from dungeonmind.application.vnext.record_publication import RecordPublicationIntent
from dungeonmind.contracts.vnext.prospective import (
    KnowledgeProspectivePublicationResult,
    ProspectiveResultBinding,
)
from dungeonmind.domain.errors import PersistenceUnavailableError

from test_record_parent_proof import PROOF, _prepare
from worldkeeper.application.commit import (
    CommitAuthorityIntegrityFailure,
    CommittedChangeOutcomeUnknown,
    CommittedChangeVerificationIntegrityFailure,
    CommittedChangeVerificationUnavailable,
    PreparedChangeConflict,
    PreparedChangeIntegrityFailure,
    PreparedChangeStale,
    WorldChangeCommitter,
)
from worldkeeper.integrations.dungeonmind.record_commit import (
    DungeonMindRecordCommitAuthority,
    RecordLinkRefused,
    RecordLookupUnavailable,
)


class Command:
    def __init__(self, prepared):
        self.intent = RecordPublicationIntent(
            prepared.space_id, prepared.prepared_change_id, "4" * 64, "5" * 64
        )
        self.result = KnowledgeProspectivePublicationResult(
            space_id=prepared.space_id,
            publication_id=prepared.prepared_change_id,
            prospective_request_sha256=self.intent.command_sha256,
            published_revision_id=self.intent.expected_published_revision_id,
            results=[
                ProspectiveResultBinding(
                    client_op_id="npc-7", result_kind="entity", durable_id="ent:person"
                ),
                ProspectiveResultBinding(
                    client_op_id="rel-4", result_kind="assertion", durable_id="asrt:link"
                ),
            ],
        )
        self.dispatch_error = None
        self.offline = False
        self.calls = []

    def prepare(self, db):
        self.calls.append("plan")
        return self.intent

    def prepare_with_readback(self, db):
        intent = self.prepare(db)
        return intent, lambda: self.read(db, intent)

    def dispatch(self, db, intent):
        assert intent == self.intent
        self.calls.append("dispatch")
        if self.dispatch_error:
            raise self.dispatch_error

    def read(self, db, intent):
        assert intent == self.intent
        self.calls.append("read")
        if self.offline:
            raise PersistenceUnavailableError("lost connection")
        return self.result


def _authority():
    return DungeonMindRecordCommitAuthority(object(), object(), lambda *_: True)


@pytest.fixture
def pending(monkeypatch):
    prepared = _prepare(graph_payload_sha256=None, record_parent=PROOF)
    command = Command(prepared)
    monkeypatch.setattr(DungeonMindRecordCommitAuthority, "_command", lambda *_: command)
    return prepared, command, WorldChangeCommitter(_authority()).commit_prepared_change


def test_snapshot_and_altered_plans_cannot_reach_the_record_writer():
    with pytest.raises(PreparedChangeIntegrityFailure, match="reviewed record"):
        _authority().commit_and_verify(_prepare())
    original = _prepare(graph_payload_sha256=None, record_parent=PROOF)
    with pytest.raises(PreparedChangeIntegrityFailure, match="prepared meaning"):
        _authority().commit_and_verify(replace(original, expected_parent_revision_id="other"))


@pytest.mark.parametrize("lost", [False, True])
def test_verified_bindings_after_dispatch_or_lost_reply(pending, lost):
    prepared, command, commit = pending
    if lost:
        command.dispatch_error = PersistenceUnavailableError("lost reply")
    saved = commit(prepared, "owner")
    assert command.calls == ["plan", "dispatch", "read"]
    assert saved.child_graph_payload_sha256 is None
    assert saved.record_child.header_sha256 == command.intent.header_sha256
    assert saved.record_child.command_sha256 == command.intent.command_sha256
    assert saved.object_results[0].durable_object_id == "ent:person"
    assert saved.assertion_results[0].semantic_role == "relationship"


@pytest.mark.parametrize("failure", [None, "plan", "checkpoint"])
def test_host_checkpoint_runs_after_plan_and_before_dispatch(pending, monkeypatch, failure):
    prepared, command, _ = pending

    def checkpoint():
        command.calls.append("checkpoint")
        if failure == "checkpoint":
            raise RuntimeError("checkpoint failed")

    authority = replace(_authority(), checkpoint_before_dispatch=checkpoint)
    if failure == "plan":
        def fail_plan(*_args):
            command.calls.append("plan")
            raise PersistenceUnavailableError("offline")

        monkeypatch.setattr(command, "prepare", fail_plan)
        with pytest.raises(CommitAuthorityIntegrityFailure, match="record plan"):
            authority.commit_and_verify(prepared)
        assert command.calls == ["plan"]
    elif failure == "checkpoint":
        with pytest.raises(RuntimeError, match="checkpoint failed"):
            authority.commit_and_verify(prepared)
        assert command.calls == ["plan", "checkpoint"]
    else:
        authority.commit_and_verify(prepared)
        assert command.calls == ["plan", "checkpoint", "dispatch", "read"]


@pytest.mark.parametrize("offline", [False, True])
def test_uncertain_outcome_is_never_a_save_without_readback(pending, offline):
    prepared, command, commit = pending
    command.dispatch_error = PersistenceUnavailableError("lost reply")
    command.offline = offline
    command.result = None
    with pytest.raises(CommittedChangeOutcomeUnknown) as error:
        commit(prepared, "owner")
    assert (
        error.value.expected_published_revision_id == command.intent.expected_published_revision_id
    )
    assert error.value.publication_id == prepared.prepared_change_id


@pytest.mark.parametrize(
    "field",
    [
        "space_id",
        "published_revision_id",
        "publication_id",
        "prospective_request_sha256",
        "status",
        "missing",
        "offline",
    ],
)
def test_successful_dispatch_still_requires_verified_readback(pending, field):
    prepared, command, commit = pending
    if field == "missing":
        command.result = None
    elif field == "offline":
        command.offline = True
    else:
        command.result = command.result.model_copy(update={field: "other"})
    error = (
        CommittedChangeVerificationUnavailable
        if command.offline
        else CommittedChangeVerificationIntegrityFailure
    )
    with pytest.raises(error) as failure:
        commit(prepared, "owner")
    assert failure.value.child_revision_id == command.intent.expected_published_revision_id


@pytest.mark.parametrize("conflict", [False, True])
def test_stale_or_conflicting_requests_stop_before_result_read(pending, conflict):
    prepared, command, commit = pending
    if conflict:
        command.dispatch_error = KnowledgePublicationIdempotencyConflictError(
            space_id=prepared.space_id, publication_id=prepared.prepared_change_id
        )
    else:
        command.dispatch_error = KnowledgeStaleParentRevisionError(
            space_id=prepared.space_id,
            expected_parent_revision_id=prepared.expected_parent_revision_id,
            actual_head_revision_id="other",
        )
    with pytest.raises(PreparedChangeConflict if conflict else PreparedChangeStale):
        commit(prepared, "owner")
    assert command.calls == ["plan", "dispatch"]


def test_committer_rejects_mixed_or_mismatched_proofs(pending):
    prepared, _, _ = pending
    witness = _authority().commit_and_verify(prepared)
    for damage in (
        dict(child_revision_id="other"),
        dict(record_child=None),
        dict(child_graph_payload_sha256="a" * 64),
    ):
        with pytest.raises(CommitAuthorityIntegrityFailure, match="record child proof"):
            WorldChangeCommitter._validate_witness(prepared, replace(witness, **damage))
    with pytest.raises(CommitAuthorityIntegrityFailure, match="snapshot child proof"):
        WorldChangeCommitter._validate_witness(_prepare(), witness)


def test_lookup_checks_exact_witness_without_dispatch(pending):
    prepared, command, commit = pending
    expected = commit(prepared, "owner")
    command.calls.clear()
    lookup = _authority().read_prepared_change
    assert lookup(prepared) == expected
    assert command.calls == ["plan", "read"]
    command.result = None
    assert lookup(prepared) is None
    assert command.calls == ["plan", "read"] * 2


@pytest.mark.parametrize(
    "field", ["published_revision_id", "prospective_request_sha256", "results"]
)
def test_lookup_rejects_wrong_receipt_or_incomplete_bindings(pending, field):
    prepared, command, _ = pending
    command.result = command.result.model_copy(
        update={field: [] if field == "results" else "other"}
    )
    with pytest.raises(CommitAuthorityIntegrityFailure):
        _authority().read_prepared_change(prepared)
    assert command.calls == ["plan", "read"]


@pytest.mark.parametrize("phase", ["plan", "read"])
@pytest.mark.parametrize("error", ["unavailable", "denied", "conflict"])
def test_lookup_failures_do_not_claim_commit_or_attempt_dispatch(
    pending, phase, error, monkeypatch
):
    prepared, command, _ = pending
    cause, expected = {
        "unavailable": (PersistenceUnavailableError("offline"), RecordLookupUnavailable),
        "denied": (PermissionError(), CommitAuthorityIntegrityFailure),
        "conflict": (
            KnowledgePublicationIdempotencyConflictError(
                space_id=prepared.space_id, publication_id=prepared.prepared_change_id
            ),
            PreparedChangeConflict,
        ),
    }[error]

    def fail(*args):
        command.calls.append(phase)
        raise cause

    monkeypatch.setattr(command, "prepare" if phase == "plan" else "read", fail)
    with pytest.raises(expected) as failure:
        _authority().read_prepared_change(prepared)
    assert not getattr(failure.value, "committed", False)
    assert command.calls == (["plan"] if phase == "plan" else ["plan", "read"])


def test_withdrawn_lookup_reuses_exact_witness_without_dispatch(pending, monkeypatch):
    from types import SimpleNamespace

    prepared, command, commit = pending
    expected = commit(prepared, "owner")
    command.calls.clear()
    receipt = SimpleNamespace(source_authority_epoch=7)
    past = SimpleNamespace(publication=command.intent, result=command.result, withdrawal_epoch=9)

    def recover(db, *, source_receipt):
        assert source_receipt is receipt
        command.calls.append("history")
        return past

    monkeypatch.setattr(command, "read_withdrawn_commit", recover, raising=False)
    lookup = _authority().read_withdrawn_change
    result = lookup(prepared, source_receipt=receipt)
    assert result.committed == expected and result.withdrawal_epoch == 9
    past = None
    assert lookup(prepared, source_receipt=receipt) is None
    assert command.calls == ["history", "history"]


@pytest.mark.parametrize(
    "issue", ["child", "identity", "binding", "epoch", "denied", "conflict", "offline"]
)
def test_withdrawal_never_substitutes_for_an_exact_commit(pending, monkeypatch, issue):
    from types import SimpleNamespace

    prepared, command, _ = pending
    receipt = SimpleNamespace(source_authority_epoch=7)

    def recover(db, *, source_receipt):
        command.calls.append("history")
        if issue == "denied":
            raise PermissionError
        if issue == "offline":
            raise PersistenceUnavailableError("offline")
        if issue == "conflict":
            raise KnowledgePublicationIdempotencyConflictError(
                space_id=prepared.space_id, publication_id=prepared.prepared_change_id
            )
        result, pin = command.result, command.intent
        if issue == "identity":
            pin = replace(pin, publication_id="other")
            result = result.model_copy(update={"publication_id": "other"})
        if issue == "binding":
            result = result.model_copy(update={"results": []})
        if issue == "child":
            result = result.model_copy(update={"published_revision_id": "other"})
        return SimpleNamespace(
            publication=pin, result=result, withdrawal_epoch=7 if issue == "epoch" else 8
        )

    monkeypatch.setattr(command, "read_withdrawn_commit", recover, raising=False)
    expected = {"conflict": PreparedChangeConflict, "offline": RecordLookupUnavailable}
    with pytest.raises(expected.get(issue, CommitAuthorityIntegrityFailure)):
        _authority().read_withdrawn_change(prepared, source_receipt=receipt)
    assert command.calls == ["history"]


def test_withdrawn_lookup_rejects_snapshot_and_altered_plan_before_core():
    original = _prepare(graph_payload_sha256=None, record_parent=PROOF)
    for invalid in [_prepare(), replace(original, expected_parent_revision_id="other")]:
        with pytest.raises(PreparedChangeIntegrityFailure):
            _authority().read_withdrawn_change(invalid, source_receipt=object())


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (RecordLinkAdmissionDenied("hidden"), RecordLinkRefused),
        (PermissionError("access changed"), CommitAuthorityIntegrityFailure),
    ],
)
def test_only_a_definite_locked_link_refusal_can_reject_the_connection(pending, error, expected):
    prepared, command, commit = pending
    command.dispatch_error = error
    with pytest.raises(expected) as failure:
        commit(prepared, "owner")
    assert str(error) not in str(failure.value)
    assert command.calls == ["plan", "dispatch"]


@pytest.fixture
def record_driver(monkeypatch):
    import sys
    from types import SimpleNamespace

    # The coordinator package also runs without the optional PostgreSQL driver.
    monkeypatch.setitem(
        sys.modules,
        "dungeonmind.infrastructure.postgres.record_add",
        SimpleNamespace(RecordAddCommand=SimpleNamespace),
    )

    class Passage(SimpleNamespace):
        pass

    monkeypatch.setitem(
        sys.modules,
        "dungeonmind.infrastructure.postgres.record_admission",
        SimpleNamespace(RecordAdmissionUse=Passage),
    )

    class Extension(SimpleNamespace):
        pass

    monkeypatch.setitem(
        sys.modules,
        "dungeonmind.infrastructure.postgres.record_extension_passage",
        SimpleNamespace(RecordExtensionUse=Extension),
    )

    class Document(SimpleNamespace):
        pass

    monkeypatch.setitem(
        sys.modules,
        "dungeonmind.infrastructure.postgres.record_document",
        SimpleNamespace(RecordDocumentUse=Document),
    )

    class Pdf(SimpleNamespace):
        pass

    monkeypatch.setitem(
        sys.modules,
        "dungeonmind.infrastructure.postgres.record_pdf_support",
        SimpleNamespace(RecordPdfUse=Pdf),
    )
    return Passage


def test_link_admission_is_bound_to_the_same_command_as_the_review(record_driver):
    prepared = _prepare(graph_payload_sha256=None, record_parent=PROOF)
    gate = object()
    authority = replace(_authority(), link_admission=gate)
    command = authority._command(prepared)
    assert command.link_admission is gate
    assert command.authorize is authority.authorize and command.source is authority.source
    assert command.expected_parent_header_sha256 == PROOF.header_sha256
    assert command.publication.expected_parent_revision_id == prepared.expected_parent_revision_id
    assert _authority()._command(prepared).link_admission is None



def test_review_bound_writer_checks_exact_compiled_contribution_and_current_access(record_driver):
    prepared = _prepare(graph_payload_sha256=None, record_parent=PROOF)
    allowed = True
    connection = object()

    def check_access(conn, _contribution):
        assert conn is connection
        return allowed

    authority = replace(_authority(), authorize=check_access, expected_review=prepared)
    command = authority._command(prepared)
    exact = command.contribution.model_copy(deep=True)
    assert command.authorize(connection, exact)
    assert not command.authorize(connection, exact.model_copy(update={"items": []}))
    allowed = False
    assert not command.authorize(connection, exact)

    def restore_items(conn, contribution):
        assert conn is connection
        contribution.items.extend(exact.items)
        return True

    editing_authority = replace(authority, authorize=restore_items)
    editing_command = editing_authority._command(prepared)
    assert exact.items
    assert not editing_command.authorize(connection, exact.model_copy(update={"items": []}))


def test_review_bound_writer_rejects_a_different_review_before_compiling(monkeypatch):
    from worldkeeper.integrations.dungeonmind import record_commit

    prepared = _prepare(graph_payload_sha256=None, record_parent=PROOF)
    authority = replace(_authority(), expected_review=prepared)
    monkeypatch.setattr(
        record_commit,
        "compile_prepared_change_to_dungeonmind",
        lambda *_: pytest.fail("a different review reached the compiler"),
    )
    with pytest.raises(PreparedChangeIntegrityFailure, match="different prepared review"):
        authority.commit_and_verify(replace(prepared, warnings=("changed review",)))


def test_passage_requires_the_exact_reviewed_parent_and_source(record_driver):
    from types import SimpleNamespace

    prepared = _prepare(graph_payload_sha256=None, record_parent=PROOF)
    (witness,) = prepared.evidence_witnesses
    fields = {
        "space_id": prepared.space_id,
        "revision_id": prepared.expected_parent_revision_id,
        "admission_id": PROOF.source_publication_id,
        "evidence_ref_id": witness.evidence_ref_id,
        "source_artifact_id": witness.source_artifact_id,
        "source_revision_id": witness.source_revision_id,
    }
    source = record_driver(selection=SimpleNamespace(**fields))
    gate = object()
    command = replace(_authority(), source=source, link_admission=gate)._command(prepared)
    assert command.link_admission is gate
    assert command.source is source
    assert command.expected_parent_header_sha256 == PROOF.header_sha256
    assert command.source_intent == RecordPublicationIntent(
        prepared.space_id,
        PROOF.source_publication_id,
        PROOF.source_command_sha256,
        PROOF.source_header_sha256,
    )
    for field in fields:
        changed = record_driver(selection=SimpleNamespace(**{**fields, field: "other"}))
        with pytest.raises(PreparedChangeIntegrityFailure, match="passage differs"):
            replace(_authority(), source=changed)._command(prepared)


def test_record_extension_uses_its_own_publication_at_a_later_parent(record_driver):
    from types import SimpleNamespace

    from dungeonmind.infrastructure.postgres.record_extension_passage import RecordExtensionUse

    from test_wk3_prepare_world_change import authority_witness

    proof = replace(PROOF, source_publication_id="extension:second")
    original = authority_witness().evidence_witnesses[0]
    witness = replace(original, source_span_ref_id="span:second")
    prepared = _prepare(
        graph_payload_sha256=None, record_parent=proof, evidence_witnesses=(witness,)
    )
    fields = dict(
        space_id=prepared.space_id,
        revision_id=prepared.expected_parent_revision_id,
        source_epoch=3,
        extension_id=proof.source_publication_id,
        evidence_ref_id=witness.evidence_ref_id,
        source_artifact_id=witness.source_artifact_id,
        source_revision_id=witness.source_revision_id,
    )

    def authority(**changes):
        use = RecordExtensionUse(selection=SimpleNamespace(**(fields | changes)))
        return replace(_authority(), source=use)

    selected = authority()
    command = selected._command(prepared)
    assert command.source is selected.source
    assert command.expected_parent_header_sha256 == proof.header_sha256
    assert command.source_intent == RecordPublicationIntent(
        prepared.space_id,
        proof.source_publication_id,
        proof.source_command_sha256,
        proof.source_header_sha256,
    )
    assert proof.header_sha256 != command.source_intent.header_sha256
    for field in fields:
        changed = {field: True if field == "source_epoch" else "other"}
        with pytest.raises(PreparedChangeIntegrityFailure, match="passage differs"):
            authority(**changed)._command(prepared)
    with pytest.raises(PreparedChangeIntegrityFailure):
        authority(extension_id=PROOF.source_publication_id)._command(prepared)
    with pytest.raises(PreparedChangeIntegrityFailure):
        selected._command(_prepare(graph_payload_sha256=None, record_parent=proof))
