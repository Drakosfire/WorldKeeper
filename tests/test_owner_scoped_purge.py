"""Disposable owner-scoped purge boundary proofs; no user data is touched."""

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace

import pytest

from worldkeeper.application import (
    GraphObjectPurgeTarget,
    NativePdfSourceRevisionPurgeTarget,
    OwnerScopedPurgeCoordinator,
    PurgeAuthorityIntegrityFailure,
    PurgeAuthorityPreview,
    PurgeAuthorityResult,
    PurgeAuthorityUnavailable,
    PurgeBlocked,
    PurgeBlocker,
    PurgeConfirmationMismatch,
    PurgeCounts,
    PurgeOutcomeUnknown,
    PurgePartialFailure,
    PurgePreviewRequest,
    PurgeVersionConflict,
    WorldPurgeTarget,
)


class FakePurgeAuthority:
    def __init__(
        self,
        *,
        affected: PurgeCounts,
        protected: PurgeCounts | None = None,
        blockers: tuple[PurgeBlocker, ...] = (),
        mode: str = "normal",
    ) -> None:
        self.affected = affected
        self.protected = protected if protected is not None else PurgeCounts()
        self.blockers = blockers
        self.mode = mode
        self.version = "version:1"
        self.commit_calls = 0
        self.preview_calls = 0
        self.recover_calls = 0
        self.results: dict[str, PurgeAuthorityResult] = {}
        self.scope_mismatch = False
        self.force_stale = False
        self.recovery_unavailable = False

    def preview_purge(self, request: PurgePreviewRequest) -> PurgeAuthorityPreview:
        self.preview_calls += 1
        owner = "owner:other" if self.scope_mismatch else request.owner_id
        return PurgeAuthorityPreview(
            owner_id=owner,
            target=request.target,
            authority_version=self.version,
            affected=self.affected,
            protected_shared=self.protected,
            blockers=self.blockers,
        )

    def commit_purge(self, command):
        self.commit_calls += 1
        prior = self.results.get(command.purge_id)
        if prior is not None and prior.status == "completed":
            return prior
        if self.force_stale and prior is None:
            raise PurgeVersionConflict("authority version changed")
        if self.mode == "unknown":
            raise PurgeAuthorityUnavailable("connection lost")
        if self.mode == "partial_once" and prior is None:
            partial = PurgeAuthorityResult(
                purge_id=command.purge_id,
                owner_id=command.owner_id,
                target=command.target,
                status="partial",
                authority_version_before=command.expected_authority_version,
                authority_version_after="version:1-partial",
                deleted=PurgeCounts(objects=1),
                remaining=PurgeCounts(
                    assertions=self.affected.assertions,
                    evidence_refs=self.affected.evidence_refs,
                    revisions=self.affected.revisions,
                ),
                protected_shared=self.protected,
                shared_data_preserved=True,
            )
            self.results[command.purge_id] = partial
            return partial
        completed = PurgeAuthorityResult(
            purge_id=command.purge_id,
            owner_id=command.owner_id,
            target=command.target,
            status="completed",
            authority_version_before=command.expected_authority_version,
            authority_version_after="version:2",
            deleted=self.affected,
            shared_data_preserved=True,
            protected_shared=self.protected,
        )
        self.results[command.purge_id] = completed
        if self.mode == "lost_response":
            raise PurgeAuthorityUnavailable("response lost after durable completion")
        return completed

    def recover_purge(self, owner_id: str, target, purge_id: str):
        self.recover_calls += 1
        if self.recovery_unavailable:
            raise PurgeAuthorityUnavailable("recovery probe unavailable")
        result = self.results.get(purge_id)
        if result is not None and (result.owner_id != owner_id or result.target != target):
            return None
        return result


def object_request() -> PurgePreviewRequest:
    return PurgePreviewRequest(
        owner_id="owner:alice",
        target=GraphObjectPurgeTarget("space:w", "ent:npc-1"),
    )


def world_request() -> PurgePreviewRequest:
    return PurgePreviewRequest(
        owner_id="owner:alice",
        target=WorldPurgeTarget("space:w"),
    )


def test_graph_object_preview_binds_owner_target_exact_version_counts_and_confirmation() -> None:
    authority = FakePurgeAuthority(affected=PurgeCounts(objects=1, assertions=3, evidence_refs=2))
    service = OwnerScopedPurgeCoordinator(authority)

    first = service.preview_purge(object_request())
    second = service.preview_purge(object_request())

    assert first == second
    assert first.eligible is True
    assert first.owner_id == "owner:alice"
    assert first.authority_version == "version:1"
    assert first.affected == PurgeCounts(objects=1, assertions=3, evidence_refs=2)
    assert first.purge_id.startswith("purge:")
    assert len(first.confirmation) == 64


def test_world_purge_preserves_shared_data_and_replays_same_result() -> None:
    affected = PurgeCounts(
        objects=7,
        assertions=11,
        evidence_refs=4,
        revisions=5,
        receipts=2,
    )
    protected = PurgeCounts(objects=2, source_records=3)
    authority = FakePurgeAuthority(affected=affected, protected=protected)
    service = OwnerScopedPurgeCoordinator(authority)
    preview = service.preview_purge(world_request())

    committed = service.commit_purge(
        preview,
        preview.confirmation,
        confirmed_by="user:alice",
    )
    replayed = service.commit_purge(
        preview,
        preview.confirmation,
        confirmed_by="user:alice",
    )

    assert committed == replayed
    assert committed.deleted == affected
    assert committed.protected_shared == protected
    assert committed.recovered is False
    assert authority.commit_calls == 2


def test_shared_reference_blocker_prevents_any_commit() -> None:
    blocker = PurgeBlocker(
        code="shared_reference",
        count=2,
        detail="non-owned assertions still reference this object",
    )
    authority = FakePurgeAuthority(
        affected=PurgeCounts(objects=1),
        protected=PurgeCounts(assertions=2),
        blockers=(blocker,),
    )
    service = OwnerScopedPurgeCoordinator(authority)
    preview = service.preview_purge(object_request())

    assert preview.eligible is False
    with pytest.raises(PurgeBlocked) as error:
        service.commit_purge(preview, preview.confirmation, confirmed_by="user:alice")
    assert error.value.blockers == (blocker,)
    assert authority.commit_calls == 0


def test_confirmation_is_bound_to_exact_preview_content() -> None:
    authority = FakePurgeAuthority(affected=PurgeCounts(objects=1))
    service = OwnerScopedPurgeCoordinator(authority)
    preview = service.preview_purge(object_request())

    with pytest.raises(PurgeConfirmationMismatch):
        service.commit_purge(preview, "0" * 64, confirmed_by="user:alice")

    tampered = preview.__class__(
        owner_id=preview.owner_id,
        target=preview.target,
        authority_version="version:other",
        affected=preview.affected,
        protected_shared=preview.protected_shared,
        blockers=preview.blockers,
        purge_id=preview.purge_id,
        confirmation=preview.confirmation,
    )
    with pytest.raises(PurgeConfirmationMismatch):
        service.commit_purge(
            tampered,
            tampered.confirmation,
            confirmed_by="user:alice",
        )
    assert authority.commit_calls == 0


def test_exact_version_conflict_fails_without_retrying_different_meaning() -> None:
    authority = FakePurgeAuthority(affected=PurgeCounts(objects=1))
    service = OwnerScopedPurgeCoordinator(authority)
    preview = service.preview_purge(object_request())
    authority.force_stale = True

    with pytest.raises(PurgeVersionConflict):
        service.commit_purge(preview, preview.confirmation, confirmed_by="user:alice")
    assert authority.commit_calls == 1
    assert authority.recover_calls == 0


def test_partial_failure_is_retry_safe_and_same_preview_can_complete() -> None:
    affected = PurgeCounts(objects=1, assertions=2, evidence_refs=1, revisions=1)
    authority = FakePurgeAuthority(affected=affected, mode="partial_once")
    service = OwnerScopedPurgeCoordinator(authority)
    preview = service.preview_purge(object_request())

    with pytest.raises(PurgePartialFailure) as error:
        service.commit_purge(preview, preview.confirmation, confirmed_by="user:alice")
    assert error.value.retry_safe is True
    assert error.value.result.remaining == PurgeCounts(
        assertions=2,
        evidence_refs=1,
        revisions=1,
    )

    completed = service.commit_purge(
        preview,
        preview.confirmation,
        confirmed_by="user:alice",
    )
    assert completed.purge_id == preview.purge_id
    assert completed.deleted == affected
    assert authority.commit_calls == 2


def test_recovery_reports_partial_state_without_mutating_again() -> None:
    affected = PurgeCounts(objects=1, assertions=1)
    authority = FakePurgeAuthority(affected=affected, mode="partial_once")
    service = OwnerScopedPurgeCoordinator(authority)
    preview = service.preview_purge(object_request())

    with pytest.raises(PurgePartialFailure):
        service.commit_purge(preview, preview.confirmation, confirmed_by="user:alice")
    commits = authority.commit_calls

    with pytest.raises(PurgePartialFailure) as error:
        service.recover_purge(preview, preview.confirmation)
    assert error.value.retry_safe is True
    assert authority.commit_calls == commits
    assert authority.recover_calls == 1


def test_lost_response_recovers_completed_result_from_durable_authority() -> None:
    affected = PurgeCounts(objects=1, assertions=2)
    authority = FakePurgeAuthority(affected=affected, mode="lost_response")
    service = OwnerScopedPurgeCoordinator(authority)
    preview = service.preview_purge(object_request())

    result = service.commit_purge(
        preview,
        preview.confirmation,
        confirmed_by="user:alice",
    )

    assert result.deleted == affected
    assert result.recovered is True
    assert authority.commit_calls == 1
    assert authority.recover_calls == 1


def test_unknown_outcome_is_retry_safe_and_worldkeeper_keeps_no_recovery_ledger() -> None:
    authority = FakePurgeAuthority(
        affected=PurgeCounts(objects=1),
        mode="unknown",
    )
    service = OwnerScopedPurgeCoordinator(authority)
    preview = service.preview_purge(object_request())

    with pytest.raises(PurgeOutcomeUnknown) as error:
        service.commit_purge(preview, preview.confirmation, confirmed_by="user:alice")
    assert error.value.retry_safe is True
    assert error.value.purge_id == preview.purge_id
    assert authority.recover_calls == 1


def test_unavailable_recovery_probe_is_classified_as_retry_safe_unknown() -> None:
    authority = FakePurgeAuthority(
        affected=PurgeCounts(objects=1),
        mode="unknown",
    )
    authority.recovery_unavailable = True
    service = OwnerScopedPurgeCoordinator(authority)
    preview = service.preview_purge(object_request())

    with pytest.raises(PurgeOutcomeUnknown) as error:
        service.commit_purge(preview, preview.confirmation, confirmed_by="user:alice")
    assert error.value.retry_safe is True
    assert error.value.purge_id == preview.purge_id
    assert authority.recover_calls == 1


def test_preview_scope_mismatch_fails_closed() -> None:
    authority = FakePurgeAuthority(affected=PurgeCounts(objects=1))
    authority.scope_mismatch = True
    service = OwnerScopedPurgeCoordinator(authority)

    with pytest.raises(PurgeAuthorityIntegrityFailure, match="scope mismatch"):
        service.preview_purge(object_request())


def test_result_cannot_hide_missing_owner_data_or_shared_data_loss() -> None:
    affected = PurgeCounts(objects=1, assertions=2)
    protected = PurgeCounts(assertions=3)
    authority = FakePurgeAuthority(affected=affected, protected=protected)
    service = OwnerScopedPurgeCoordinator(authority)
    preview = service.preview_purge(object_request())

    bad = PurgeAuthorityResult(
        purge_id=preview.purge_id,
        owner_id=preview.owner_id,
        target=preview.target,
        status="completed",
        authority_version_before=preview.authority_version,
        authority_version_after="version:2",
        deleted=PurgeCounts(objects=1, assertions=1),
        protected_shared=protected,
        shared_data_preserved=True,
    )
    authority.results[preview.purge_id] = bad

    with pytest.raises(PurgeAuthorityIntegrityFailure, match="reviewed impact"):
        service.commit_purge(preview, preview.confirmation, confirmed_by="user:alice")

    authority.results[preview.purge_id] = PurgeAuthorityResult(
        purge_id=preview.purge_id,
        owner_id=preview.owner_id,
        target=preview.target,
        status="completed",
        authority_version_before=preview.authority_version,
        authority_version_after="version:2",
        deleted=affected,
        protected_shared=protected,
        shared_data_preserved=False,
    )
    with pytest.raises(PurgeAuthorityIntegrityFailure, match="shared-data"):
        service.commit_purge(preview, preview.confirmation, confirmed_by="user:alice")


def pdf_request() -> PurgePreviewRequest:
    return PurgePreviewRequest(
        "owner:alice", NativePdfSourceRevisionPurgeTarget("space:w", "srev:first")
    )


def test_pdf_confirmation_binds_exact_revision_and_count_dimensions() -> None:
    counts = PurgeCounts(source_records=1, source_bytes=4096)
    authority = FakePurgeAuthority(affected=counts, protected=counts)
    service = OwnerScopedPurgeCoordinator(authority)
    preview = service.preview_purge(pdf_request())
    # The guarded adapter and a restored host journal must derive the same v1 identity.
    assert (
        preview.purge_id == "purge:5ac9c40588f7ee185f674357c35ae788d2536d070939ca350d9ead7f4a3bcb8b"
    )
    changes = [
        {"owner_id": "owner:other"},
        {"target": NativePdfSourceRevisionPurgeTarget("space:other", "srev:first")},
        {"target": NativePdfSourceRevisionPurgeTarget("space:w", "srev:second")},
        {"target": GraphObjectPurgeTarget("space:w", "srev:first")},
        {"target": WorldPurgeTarget("space:w")},
        {"authority_version": "version:2"},
        {"protected_shared": replace(counts, source_bytes=4095)},
        {"blockers": (PurgeBlocker("dependent_citations", 1),)},
    ]
    for name in ("source_bytes", "source_records", "citations", "publications", "revisions"):
        changes.append({"affected": replace(counts, **{name: 2})})
    for change in changes:
        altered = replace(preview, **change)
        with pytest.raises(PurgeConfirmationMismatch):
            service.commit_purge(altered, preview.confirmation, "user:alice")
        with pytest.raises(PurgeConfirmationMismatch):
            service.recover_purge(altered, preview.confirmation)
    assert authority.commit_calls == authority.recover_calls == 0


def test_pdf_receipt_recovery_is_target_bound_and_never_repeats_the_write() -> None:
    counts = PurgeCounts(source_records=1, source_bytes=4096)
    authority = FakePurgeAuthority(affected=counts, protected=counts, mode="lost_response")
    service = OwnerScopedPurgeCoordinator(authority)
    preview = service.preview_purge(pdf_request())
    result = service.commit_purge(preview, preview.confirmation, "user:alice")
    assert result.recovered and result.target == pdf_request().target
    assert result.deleted == result.protected_shared == counts
    assert service.recover_purge(preview, preview.confirmation) == result
    assert authority.commit_calls == 1
    assert authority.recover_calls == 2


def test_pdf_cannot_commit_or_recover_with_unresolved_dependencies() -> None:
    blockers = tuple(
        PurgeBlocker(code, 1)
        for code in (
            "graph_evidence",
            "dependent_citations",
            "dependent_revisions",
            "publication_dependency",
            "shared_source_bytes",
        )
    )
    authority = FakePurgeAuthority(affected=PurgeCounts(), blockers=blockers)
    service = OwnerScopedPurgeCoordinator(authority)
    preview = service.preview_purge(pdf_request())
    assert not preview.eligible and preview.blockers == blockers
    with pytest.raises(PurgeBlocked):
        service.commit_purge(preview, preview.confirmation, "user:alice")
    with pytest.raises(PurgeBlocked):
        service.recover_purge(preview, preview.confirmation)
    assert authority.commit_calls == authority.recover_calls == 0


@pytest.mark.parametrize("invalid", [True, 1.5, "1", 0, -1])
def test_blocker_count_requires_a_positive_integer(invalid) -> None:
    with pytest.raises(ValueError):
        PurgeBlocker("shared_source_bytes", invalid)


def test_unknown_target_cannot_alias_a_world() -> None:
    with pytest.raises(ValueError, match="unsupported purge target"):
        PurgePreviewRequest("owner:alice", SimpleNamespace(space_id="space:w"))


def test_preview_requires_a_version_and_immutable_unique_blockers() -> None:
    authority = FakePurgeAuthority(affected=PurgeCounts())
    service = OwnerScopedPurgeCoordinator(authority)
    authority.version = " "
    with pytest.raises(PurgeAuthorityIntegrityFailure, match="authority version"):
        service.preview_purge(pdf_request())
    authority.version = "version:1"
    blocker = PurgeBlocker("graph_evidence", 1)
    for bad in ([blocker], (blocker, blocker), (None,)):
        authority.blockers = bad
        with pytest.raises(PurgeAuthorityIntegrityFailure, match="blocker"):
            service.preview_purge(pdf_request())


@pytest.mark.parametrize(
    "changes",
    [
        {"shared_data_preserved": "false"},
        {"shared_data_preserved": 1},
        {"protected_shared": PurgeCounts(source_records=1)},
        {"authority_version_after": " "},
        {"authority_version_before": "other"},
        {"owner_id": "owner:other"},
        {"target": NativePdfSourceRevisionPurgeTarget("space:w", "srev:other")},
        {"purge_id": "purge:other"},
        {"deleted": PurgeCounts(source_records=1, source_bytes=4095)},
        {"remaining": PurgeCounts(publications=1)},
        {"status": "partial", "remaining": PurgeCounts(source_bytes=1)},
        {"status": "partial", "remaining": PurgeCounts()},
    ],
)
def test_malformed_recovered_pdf_proof_cannot_release_cleanup(changes, monkeypatch) -> None:
    counts = PurgeCounts(source_records=1, source_bytes=4096)
    authority = FakePurgeAuthority(affected=counts, protected=counts)
    service = OwnerScopedPurgeCoordinator(authority)
    preview = service.preview_purge(pdf_request())
    service.commit_purge(preview, preview.confirmation, "user:alice")
    bad = replace(authority.results[preview.purge_id], **changes)
    monkeypatch.setattr(authority, "recover_purge", lambda *_: bad)
    with pytest.raises(PurgeAuthorityIntegrityFailure):
        service.recover_purge(preview, preview.confirmation)
    assert authority.commit_calls == 1


def test_authority_must_explicitly_attest_shared_data_survived() -> None:
    with pytest.raises(TypeError, match="shared_data_preserved"):
        PurgeAuthorityResult(
            purge_id="purge:fixture",
            owner_id="owner:alice",
            target=pdf_request().target,
            status="completed",
            authority_version_before="v1",
            authority_version_after="v2",
            deleted=PurgeCounts(source_records=1),
            protected_shared=PurgeCounts(),
        )
