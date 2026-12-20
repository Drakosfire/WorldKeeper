"""Disposable port fixtures for the WorldKeeper permanent deletion contract."""

from copy import deepcopy
from dataclasses import asdict, replace
from typing import Any

import pytest
from dungeonmind.domain.canonical import canonical_sha256
from dungeonmind.domain.errors import (
    DungeonMindError,
    PersistenceIntegrityError,
    PersistenceUnavailableError,
)

from worldkeeper import (
    GraphObjectPurgeTarget,
    NativePdfSourceRevisionPurgeTarget,
    OwnerScopedPurgeCoordinator,
    PurgeAuthorityIntegrityFailure,
    PurgeBlocked,
    PurgeCommand,
    PurgeConfirmationMismatch,
    PurgeOutcomeUnknown,
    PurgePreviewRequest,
    PurgeVersionConflict,
    ReservedWorldPurgeTarget,
    VerifiedPurgeCancellation,
    WorldPurgeTarget,
)
from worldkeeper.integrations.dungeonmind import DungeonMindPurgeAuthority

OWNER = "fixture:owner"


def intent(kind="entity"):
    return {
        "operation_id": "bc2a67eb-b68a-4cdd-830c-ae476ff6041a",
        "owner_subject": OWNER,
        "managed_world_id": "fixture",
        "space_id": "world:fixture",
        "binding_version": 2,
        "catalog_revision": 3,
        "inventory_sha256": "1" * 64,
        "expected_revision_id": "rev:parent",
        "target_kind": kind,
        "target_id": {
            "world": "world:fixture",
            "entity": "ent:fixture",
            "assertion": "asrt:fixture",
            "pdf_revision": "srcrev:fixture",
        }[kind],
        **({"content_sha256": "b" * 64} if kind == "pdf_revision" else {}),
    }


def impact(request):
    counts = {
        "entities": 1,
        "assertions": 4,
        "aliases": 1,
        "evidence": 0,
        "revisions": 2,
        "native_sources": 0,
        "pdf_sources": 0,
        "pdf_bytes": 0,
        "affected_rows": 7,
        "receipts": 0,
        "publications": 0,
    }
    if "absent_provisioning_id" in request:
        return dict.fromkeys(counts, 0)
    if request["target_kind"] == "world":
        counts.update(
            entities=3,
            evidence=4,
            native_sources=1,
            pdf_sources=1,
            pdf_bytes=710,
            receipts=2,
            publications=1,
        )
    if request["target_kind"] == "assertion":
        counts.update(entities=0, assertions=1, aliases=0)
    if request["target_kind"] == "pdf_revision":
        counts.update(
            entities=0,
            assertions=0,
            aliases=0,
            revisions=0,
            pdf_sources=1,
            pdf_bytes=710,
            affected_rows=1,
        )
    return counts


def protected(request):
    counts = dict.fromkeys(impact(request), 0)
    if request["target_kind"] != "world":
        counts.update(evidence=2, native_sources=1, receipts=3, publications=2, aliases=1)
    return counts


def seal(request, counts):
    payload = {
        "schema_version": "dm_deletion_preview_v1",
        "request": request,
        "counts": counts,
        "protected_shared": protected(request),
        "state_sha256": "a" * 64,
    }
    return {**payload, "preview_sha256": canonical_sha256(payload)}


class Refused(DungeonMindError):
    code = "deletion_refused"


class Fixture:
    """Only a test double. Native persistence and owner locking belong to their owners."""

    def __init__(self):
        self.calls = []
        self.commits = 0
        self.saved: dict[str, Any] | None = None
        self.lost_response = False
        self.confirm_error: Exception | None = None
        self.read_error: Exception | None = None
        self.hidden = False
        self.refusal = None

    def preview(self, *, request):
        self.calls.append("preview")
        if self.refusal:
            raise Refused(details={"reason": self.refusal, "blockers": {self.refusal: 1}})
        return seal(request, impact(request))

    def confirm(self, *, request, preview_sha256, confirmed, purge_id):
        self.calls.append("confirm")
        assert confirmed is True
        assert preview_sha256 == seal(request, impact(request))["preview_sha256"]
        if self.confirm_error:
            raise self.confirm_error
        if self.refusal:
            raise Refused(details={"reason": self.refusal, "blockers": {self.refusal: 1}})
        if self.saved is None:
            self.commits += 1
            self.saved = {
                "schema_version": "dm_deletion_receipt_v1",
                "request_sha256": canonical_sha256(request),
                "preview_sha256": preview_sha256,
                "counts": impact(request),
                "purge_id": purge_id,
                "protected_shared": protected(request),
                "result_revision_id": {
                    "world": None,
                    "pdf_revision": request.get("expected_revision_id"),
                }.get(request["target_kind"], "rev:child"),
            }
        if self.lost_response:
            raise ConnectionError("fixture lost response")
        return deepcopy(self.saved)

    def receipt(self, *, request, preview_sha256, purge_id):
        self.calls.append("receipt")
        assert preview_sha256 == seal(request, impact(request))["preview_sha256"]
        if self.read_error:
            raise self.read_error
        return None if self.hidden else self.saved


def adapter(native, request, stored=None):
    return DungeonMindPurgeAuthority(
        authority=native, actor_subject=OWNER, request=request, native_preview=stored
    )


def query(request):
    space = request["space_id"]
    target = (
        WorldPurgeTarget(space)
        if request["target_kind"] == "world"
        else GraphObjectPurgeTarget(space, request["target_id"])
    )
    if request["target_kind"] == "pdf_revision":
        target = NativePdfSourceRevisionPurgeTarget(space, request["target_id"])
    return PurgePreviewRequest(owner_id=OWNER, target=target)


def prepare(native, kind="entity"):
    request = intent(kind)
    port = adapter(native, request)
    service = OwnerScopedPurgeCoordinator(port)
    return service, port, service.preview_purge(query(request))


@pytest.mark.parametrize("kind", ["world", "entity", "assertion", "pdf_revision"])
def test_review_then_explicit_confirm_and_independent_verified_replay(kind):
    native = Fixture()
    service, port, preview = prepare(native, kind)
    stored = port.native_preview
    assert stored is not None
    assert stored["counts"] == impact(intent(kind))
    assert preview.authority_version == stored["preview_sha256"]
    assert preview.affected.objects == stored["counts"]["entities"]
    assert preview.affected.source_records == {"world": 2, "pdf_revision": 1}.get(kind, 0)
    assert preview.affected.source_bytes == stored["counts"]["pdf_bytes"]
    assert preview.affected.publications == stored["counts"]["publications"]
    assert preview.protected_shared.publications == stored["protected_shared"]["publications"]
    assert preview.protected_shared.evidence_refs == (0 if kind == "world" else 2)
    assert preview.affected.receipts == (2 if kind == "world" else 0)
    assert native.commits == 0
    assert port.recover_purge(OWNER, preview.target, preview.purge_id) is None
    result = service.commit_purge(preview, preview.confirmation, OWNER)
    assert native.calls == ["preview", "receipt", "confirm", "receipt"]
    assert port.native_receipt == native.saved
    assert result.deleted == preview.affected
    assert result.protected_shared == preview.protected_shared
    assert result.authority_version_after == (
        canonical_sha256(native.saved) if kind in {"world", "pdf_revision"} else "rev:child"
    )
    receipt = port.native_receipt
    assert receipt is not None and native.saved is not None
    receipt["counts"]["entities"] = 99
    assert port.native_receipt == native.saved
    restarted = OwnerScopedPurgeCoordinator(adapter(native, intent(kind), stored))
    stored["counts"]["entities"] = 99
    assert restarted.commit_purge(preview, preview.confirmation, OWNER) == result
    assert native.commits == 1
    original = port.native_preview
    assert original is not None and original["counts"] == impact(intent(kind))


def test_only_authenticated_owner_can_issue_each_call():
    native = Fixture()
    service, port, preview = prepare(native)
    for actor in ["", "shared:write", OWNER + " ", None]:
        with pytest.raises(PermissionError):
            DungeonMindPurgeAuthority(authority=native, actor_subject=actor, request=intent())
    other = "shared:write"
    with pytest.raises(PermissionError):
        port.preview_purge(replace(query(intent()), owner_id=other))
    with pytest.raises(PurgeConfirmationMismatch):
        service.commit_purge(preview, preview.confirmation, other)
    with pytest.raises(PurgeConfirmationMismatch):
        port.recover_purge(other, preview.target, preview.purge_id)
    assert native.calls == ["preview"]


def test_identical_target_strings_preserve_entity_vs_assertion_intent():
    native = Fixture()
    entity, assertion = intent("entity"), intent("assertion")
    entity["target_id"] = assertion["target_id"] = "same"
    assert query(entity) == query(assertion)
    ep, ap = adapter(native, entity), adapter(native, assertion)
    es, ass = OwnerScopedPurgeCoordinator(ep), OwnerScopedPurgeCoordinator(ap)
    e, a = es.preview_purge(query(entity)), ass.preview_purge(query(assertion))
    assert e.authority_version != a.authority_version and e.purge_id != a.purge_id
    with pytest.raises(PurgeConfirmationMismatch):
        ass.commit_purge(e, e.confirmation, OWNER)
    with pytest.raises(PurgeAuthorityIntegrityFailure):
        adapter(native, assertion, ep.native_preview)
    with pytest.raises(PurgeConfirmationMismatch):
        es.recover_purge(a, a.confirmation)
    assert native.calls == ["preview", "preview"]


@pytest.mark.parametrize(
    "changes",
    [
        {"operation_id": intent()["operation_id"].upper()},
        {"space_id": " "},
        {"binding_version": True},
        {"catalog_revision": 0},
        {"inventory_sha256": "A" * 64},
        {"expected_revision_id": None},
        {"target_kind": "world"},
        {"target_kind": "time"},
        {"target_id": ""},
        {"force": True},
    ],
)
def test_invalid_intent_never_reaches_authority(changes):
    native = Fixture()
    with pytest.raises(ValueError):
        adapter(native, {**intent(), **changes})
    assert not native.calls


@pytest.mark.parametrize(
    "section,key,value",
    [
        ("request", "target_id", "ent:other"),
        ("request", "catalog_revision", 5),
        ("request", "inventory_sha256", "2" * 64),
        ("request", "binding_version", 4),
        ("request", "expected_revision_id", "rev:later"),
        ("request", "space_id", "world:elsewhere"),
        ("counts", "affected_rows", 8),
        ("counts", "affected_rows", -1),
        ("counts", "entities", True),
        ("protected_shared", "aliases", 2),
        (None, "state_sha256", "0" * 64),
        (None, "extra", None),
    ],
)
def test_changed_stored_preview_never_writes(section, key, value):
    native = Fixture()
    _, port, _ = prepare(native)
    preview = port.native_preview
    assert preview is not None
    (preview[section] if section else preview)[key] = value
    with pytest.raises(PurgeAuthorityIntegrityFailure):
        adapter(native, intent(), preview)
    assert native.calls == ["preview"]


@pytest.mark.parametrize(
    "kind,changes",
    [
        ("entity", {"entities": 2}),
        ("entity", {"pdf_sources": 1}),
        ("assertion", {"assertions": 2}),
        ("assertion", {"native_sources": 1}),
        ("assertion", {"aliases": 1}),
        ("entity", {"evidence": 1}),
        ("entity", {"entities": True}),
        ("world", {"unknown": 1}),
        ("entity", {"revisions": 0}),
        ("entity", {"pdf_bytes": 1}),
        ("pdf_revision", {"pdf_bytes": 0}),
        ("pdf_revision", {"pdf_sources": 2}),
        ("pdf_revision", {"revisions": 1}),
        ("pdf_revision", {"affected_rows": 2}),
        ("pdf_revision", {"evidence": 1}),
        ("assertion", {"affected_rows": 0}),
    ],
)
def test_even_correctly_hashed_overbroad_counts_are_rejected(kind, changes):
    native = Fixture()
    native.preview = lambda *, request: seal(request, {**impact(request), **changes})
    with pytest.raises(PurgeAuthorityIntegrityFailure):
        prepare(native, kind)


def test_authority_cannot_redirect_preview_in_place():
    def redirect(*, request):
        request["space_id"] = "world:redirect"
        return seal(request, impact(request))

    native = Fixture()
    native.preview = redirect
    request = intent()
    with pytest.raises(PurgeAuthorityIntegrityFailure):
        adapter(native, request).preview_purge(query(request))
    assert request == intent()


@pytest.mark.parametrize(
    "reason",
    ["shared_source_proof", "shared_or_busy", "external_authority", "unsupported_dependency"],
)
def test_ownership_blockers_expose_no_counts_and_never_commit(reason):
    native = Fixture()
    native.refusal = reason
    service, port, preview = prepare(native)
    assert not preview.eligible and preview.blockers[0].code == reason
    assert preview.affected.is_zero() and preview.protected_shared.is_zero()
    assert port.native_preview is None
    with pytest.raises(PurgeBlocked):
        service.commit_purge(preview, preview.confirmation, OWNER)
    assert native.calls == ["preview"]


@pytest.mark.parametrize(
    "reason",
    ["stale_preview", "stale_binding", "stale_revision", "operation_conflict", "shared_or_busy"],
)
def test_changed_native_authority_never_auto_reprepares(reason):
    native = Fixture()
    service, _, preview = prepare(native)
    native.refusal = reason
    with pytest.raises(PurgeBlocked if reason == "shared_or_busy" else PurgeVersionConflict):
        service.commit_purge(preview, preview.confirmation, OWNER)
    assert native.calls == ["preview", "confirm"]
    assert native.commits == 0


@pytest.mark.parametrize(
    "failure", ["lost_response", "missing", "read_error", "timeout", "storage"]
)
def test_unknown_outcome_and_recovery_after_restart_without_a_new_write(failure):
    native = Fixture()
    service, port, preview = prepare(native, "world")
    native.lost_response = failure == "lost_response"
    native.hidden = failure == "missing"
    native.read_error = {
        "read_error": ConnectionError(),
        "timeout": TimeoutError(),
        "storage": PersistenceUnavailableError(),
    }.get(failure)
    if failure == "lost_response":
        assert service.commit_purge(preview, preview.confirmation, OWNER).recovered
    else:
        with pytest.raises(PurgeOutcomeUnknown) as err:
            service.commit_purge(preview, preview.confirmation, OWNER)
        assert err.value.purge_id == preview.purge_id
    assert native.commits == 1
    native.hidden = False
    native.read_error = None
    restarted = OwnerScopedPurgeCoordinator(adapter(native, intent("world"), port.native_preview))
    assert restarted.recover_purge(preview, preview.confirmation).recovered
    assert native.calls.count("confirm") == 1


@pytest.mark.parametrize("outage", [None, ConnectionError()])
@pytest.mark.parametrize("child", ["rev:child", "rev:different"])
def test_automatic_recovery_checks_the_acknowledged_child(outage, child):
    native = Fixture()
    service, port, preview = prepare(native)

    def interrupted_read(**_):
        native.calls.append("receipt")
        if native.calls.count("receipt") == 1:
            if outage is not None:
                raise outage
            return None
        assert native.saved is not None
        return {**native.saved, "result_revision_id": child}

    native.receipt = interrupted_read
    if child == "rev:child":
        result = service.commit_purge(preview, preview.confirmation, OWNER)
        assert result.recovered and result.authority_version_after == child
        assert port.native_receipt == native.saved
    else:
        with pytest.raises(PurgeAuthorityIntegrityFailure):
            service.commit_purge(preview, preview.confirmation, OWNER)
        assert port.native_receipt is None
    assert native.calls == ["preview", "confirm", "receipt", "receipt"]


def test_retries_cannot_replace_the_first_acknowledgement():
    native = Fixture()
    service, port, preview = prepare(native, "assertion")
    native.hidden = True
    with pytest.raises(PurgeOutcomeUnknown):
        service.commit_purge(preview, preview.confirmation, OWNER)
    assert port.native_receipt is None and native.saved is not None
    native.hidden = False
    native.saved["result_revision_id"] = "rev:changed"
    with pytest.raises(PurgeVersionConflict):
        service.preview_purge(query(intent("assertion")))
    with pytest.raises(PurgeAuthorityIntegrityFailure):
        service.recover_purge(preview, preview.confirmation)
    with pytest.raises(PurgeAuthorityIntegrityFailure):
        service.commit_purge(preview, preview.confirmation, OWNER)
    assert port.native_receipt is None
    native.saved["result_revision_id"] = "rev:child"
    assert service.recover_purge(preview, preview.confirmation).recovered
    native.saved["result_revision_id"] = "rev:another"
    with pytest.raises(PurgeAuthorityIntegrityFailure):
        service.recover_purge(preview, preview.confirmation)
    assert native.commits == 1 and port.native_receipt is None


def test_trusted_journal_preserves_acknowledgement_across_adapter_restart():
    native = Fixture()
    _, initial, preview = prepare(native)
    journal = {}

    def pin(purge_id, digest):
        if not journal:
            assert native.calls == ["preview", "confirm"]
        return journal.setdefault(purge_id, digest)

    def reopen():
        return DungeonMindPurgeAuthority(
            authority=native,
            actor_subject=OWNER,
            request=intent(),
            native_preview=initial.native_preview,
            pin_receipt_sha256=pin,
        )

    port = reopen()
    native.read_error = ConnectionError()
    with pytest.raises(PurgeOutcomeUnknown):
        OwnerScopedPurgeCoordinator(port).commit_purge(preview, preview.confirmation, OWNER)
    assert native.saved is not None and port.native_receipt is None
    assert journal == {preview.purge_id: canonical_sha256(native.saved)}
    native.read_error = None
    native.saved["result_revision_id"] = "rev:different"
    resumed = reopen()
    with pytest.raises(PurgeAuthorityIntegrityFailure):
        OwnerScopedPurgeCoordinator(resumed).recover_purge(preview, preview.confirmation)
    assert resumed.native_receipt is None
    native.saved["result_revision_id"] = "rev:child"
    recovered = OwnerScopedPurgeCoordinator(reopen()).recover_purge(preview, preview.confirmation)
    assert recovered.recovered and recovered.authority_version_after == "rev:child"
    assert native.calls.count("confirm") == 1


@pytest.mark.parametrize("failure", [None, PermissionError()])
def test_host_journal_failure_withholds_the_receipt(failure):
    native = Fixture()
    _, initial, preview = prepare(native)

    def pin(_purge_id, _digest):
        if failure is not None:
            raise failure
        return "malformed"

    port = DungeonMindPurgeAuthority(
        authority=native,
        actor_subject=OWNER,
        request=intent(),
        native_preview=initial.native_preview,
        pin_receipt_sha256=pin,
    )
    service = OwnerScopedPurgeCoordinator(port)
    error = PermissionError if failure else PurgeAuthorityIntegrityFailure
    with pytest.raises(error):
        service.commit_purge(preview, preview.confirmation, OWNER)
    assert native.calls == ["preview", "confirm"]
    with pytest.raises(error):
        service.recover_purge(preview, preview.confirmation)
    assert native.calls == ["preview", "confirm", "receipt"]
    assert port.native_receipt is None


@pytest.mark.parametrize("phase", ["confirm", "receipt"])
@pytest.mark.parametrize(
    "failure",
    [PermissionError(), Refused(details={"reason": "unavailable"}), RuntimeError("guard denied")],
)
def test_guard_denial_is_never_retried_or_replaced_by_a_success(phase, failure):
    native = Fixture()
    service, port, preview = prepare(native)
    if phase == "confirm":
        native.confirm_error = failure
    else:
        native.read_error = failure
    with pytest.raises(type(failure)) as err:
        service.commit_purge(preview, preview.confirmation, OWNER)
    assert err.value is failure and port.native_receipt is None
    assert native.calls == ["preview", "confirm"] + (["receipt"] if phase == "receipt" else [])


def test_integrity_failure_from_confirm_never_falls_back_to_a_receipt():
    native = Fixture()
    service, port, preview = prepare(native)
    service.commit_purge(preview, preview.confirmation, OWNER)
    native.confirm_error = PersistenceIntegrityError()
    with pytest.raises(PurgeAuthorityIntegrityFailure):
        service.commit_purge(preview, preview.confirmation, OWNER)
    assert native.calls == ["preview", "confirm", "receipt", "confirm"]
    assert port.native_receipt is None


def test_conflicting_operation_on_receipt_read_is_an_integrity_failure():
    native = Fixture()
    service, port, preview = prepare(native)
    native.read_error = Refused(details={"reason": "operation_conflict"})
    with pytest.raises(PurgeAuthorityIntegrityFailure):
        service.commit_purge(preview, preview.confirmation, OWNER)
    assert native.calls == ["preview", "confirm", "receipt"]
    with pytest.raises(PurgeAuthorityIntegrityFailure):
        service.recover_purge(preview, preview.confirmation)
    assert native.commits == 1 and port.native_receipt is None


@pytest.mark.parametrize(
    "kind,changes",
    [
        ("entity", {"request_sha256": "0" * 64}),
        ("world", {"preview_sha256": "0" * 64}),
        ("entity", {"result_revision_id": None}),
        ("entity", {"result_revision_id": "rev:parent"}),
        ("world", {"result_revision_id": "rev:child"}),
        ("pdf_revision", {"result_revision_id": "rev:child"}),
        ("pdf_revision", {"counts": {**impact(intent("pdf_revision")), "pdf_bytes": 700}}),
        ("entity", {"payload": "unexpected"}),
        ("entity", {"counts": {**impact(intent()), "assertions": 1}}),
        ("entity", {"protected_shared": {**protected(intent()), "aliases": 0}}),
        ("world", {"purge_id": "purge:" + "9" * 64}),
    ],
)
def test_unrelated_or_malformed_durable_receipt_never_proves_success(kind, changes):
    native = Fixture()
    service, port, preview = prepare(native, kind)
    service.commit_purge(preview, preview.confirmation, OWNER)
    assert native.saved is not None
    native.saved.update(changes)
    with pytest.raises(PurgeAuthorityIntegrityFailure):
        service.recover_purge(preview, preview.confirmation)
    assert port.native_receipt is None


def test_mismatched_durable_revision_withholds_success_after_write():
    native = Fixture()
    service, port, preview = prepare(native)

    def wrong_receipt(**_):
        assert native.saved is not None
        return {**native.saved, "result_revision_id": "rev:wrong"}

    native.receipt = wrong_receipt
    with pytest.raises(PurgeAuthorityIntegrityFailure):
        service.commit_purge(preview, preview.confirmation, OWNER)
    assert native.commits == 1 and port.native_receipt is None


@pytest.mark.parametrize(
    "changes",
    [
        {"expected_preview_digest": "d" * 64},
        {"expected_authority_version": "d" * 64},
        {"confirmed_by": "other"},
        {"target": WorldPurgeTarget("world:fixture")},
        {"purge_id": "purge:" + "d" * 64},
    ],
)
def test_command_must_bind_both_reviews_before_native_commit(changes):
    native = Fixture()
    _, port, preview = prepare(native)
    command = PurgeCommand(
        purge_id=preview.purge_id,
        owner_id=OWNER,
        target=preview.target,
        expected_authority_version=preview.authority_version,
        expected_preview_digest=preview.purge_id.removeprefix("purge:"),
        confirmed_by=OWNER,
    )
    with pytest.raises(PurgeConfirmationMismatch):
        port.commit_purge(replace(command, **changes))
    assert native.calls == ["preview"]


def test_corrupt_receipt_stops_cleanup_instead_of_becoming_a_retry():
    native = Fixture()
    service, port, preview = prepare(native)
    native.read_error = PersistenceIntegrityError()
    with pytest.raises(PurgeAuthorityIntegrityFailure):
        service.commit_purge(preview, preview.confirmation, OWNER)
    assert native.commits == 1 and port.native_receipt is None
    assert native.calls == ["preview", "confirm", "receipt"]


def test_pdf_identity_requires_revision_space_and_exact_content_digest():
    native = Fixture()
    request = intent("pdf_revision")
    service, port, preview = prepare(native, "pdf_revision")
    assert preview.target == NativePdfSourceRevisionPurgeTarget("world:fixture", "srcrev:fixture")
    changed = {**request, "content_sha256": "a" * 64}
    with pytest.raises(PermissionError):
        service.preview_purge(query({**changed, "target_id": "another"}))
    with pytest.raises(PurgeAuthorityIntegrityFailure):
        adapter(native, changed, port.native_preview)
    with pytest.raises(ValueError):
        adapter(native, {**request, "content_sha256": "B" * 64})
    with pytest.raises(ValueError):
        adapter(native, {**intent(), "content_sha256": "a" * 64})
    with pytest.raises(ValueError):
        adapter(native, {k: v for k, v in request.items() if k != "content_sha256"})
    with pytest.raises(ValueError):
        NativePdfSourceRevisionPurgeTarget("space:w", "")
    another = adapter(native, changed)
    new_preview = OwnerScopedPurgeCoordinator(another).preview_purge(query(changed))
    assert preview.purge_id != new_preview.purge_id
    with pytest.raises(PurgeConfirmationMismatch):
        service.commit_purge(new_preview, new_preview.confirmation, OWNER)
    assert native.commits == 0


def test_multiple_pdf_dependencies_preserve_sorted_counts_and_prevent_commits():
    blockers = {
        "graph_evidence": 4,
        "publication_dependency": 2,
        "shared_source_bytes": 1,
        "dependent_citations": 5,
        "dependent_revisions": 3,
    }

    def reject(**_):
        raise Refused(details={"reason": "graph_evidence", "blockers": blockers})

    native = Fixture()
    native.preview = reject
    service, port, preview = prepare(native, "pdf_revision")
    assert [(b.code, b.count) for b in preview.blockers] == sorted(blockers.items())
    assert preview.protected_shared.publications == 2
    assert preview.protected_shared.citations == 5
    assert preview.protected_shared.revisions == 3
    assert preview.protected_shared.evidence_refs == 4
    assert port.native_preview is None
    with pytest.raises(PurgeBlocked):
        service.commit_purge(preview, preview.confirmation, OWNER)
    assert native.commits == 0
    blockers["dependent_citations"] = True
    with pytest.raises(PurgeAuthorityIntegrityFailure):
        prepare(native, "pdf_revision")


def test_pdf_bytes_are_verified_in_partial_partition_logic():
    from worldkeeper import PurgeAuthorityResult, PurgeCounts, PurgePartialFailure

    native = Fixture()
    service, port, preview = prepare(native, "pdf_revision")
    partial = PurgeAuthorityResult(
        purge_id=preview.purge_id,
        owner_id=OWNER,
        target=preview.target,
        status="partial",
        authority_version_before=preview.authority_version,
        authority_version_after="version:partial",
        deleted=PurgeCounts(source_records=1),
        protected_shared=preview.protected_shared,
        remaining=PurgeCounts(source_bytes=preview.affected.source_bytes),
        shared_data_preserved=True,
    )
    port.commit_purge = lambda command: partial
    with pytest.raises(PurgePartialFailure):
        service.commit_purge(preview, preview.confirmation, OWNER)
    port.commit_purge = lambda command: replace(partial, remaining=PurgeCounts(source_bytes=1))
    with pytest.raises(PurgeAuthorityIntegrityFailure):
        service.commit_purge(preview, preview.confirmation, OWNER)


@pytest.mark.parametrize("kind", ["entity", "assertion", "world", "pdf_revision"])
def test_recovery_refuses_changed_target_before_any_receipt_lookup(kind):
    native = Fixture()
    _, port, preview = prepare(native, kind)
    with pytest.raises(PurgeConfirmationMismatch):
        port.recover_purge(OWNER, replace(preview.target, space_id="world:other"), preview.purge_id)
    if kind != "world":
        with pytest.raises(PurgeConfirmationMismatch):
            port.recover_purge(OWNER, WorldPurgeTarget(preview.target.space_id), preview.purge_id)
    assert native.calls == ["preview"]


def reservation():
    request = intent("world")
    del request["expected_revision_id"]
    return dict(request, absent_provisioning_id="fixture:reserved")


def test_reservation_requires_exact_target_and_recovers_after_lost_ack():
    native = Fixture()
    request = reservation()
    port = adapter(native, request)
    service = OwnerScopedPurgeCoordinator(port)
    space = request["space_id"]
    assert asdict(WorldPurgeTarget(space)) == {"space_id": space}
    for wrong in (WorldPurgeTarget(space), ReservedWorldPurgeTarget(space, "other")):
        with pytest.raises(PermissionError):
            service.preview_purge(PurgePreviewRequest(OWNER, wrong))
    assert not native.calls
    target = ReservedWorldPurgeTarget(space, request["absent_provisioning_id"])
    preview = service.preview_purge(PurgePreviewRequest(OWNER, target))
    assert preview.eligible and preview.affected.is_zero()
    native.lost_response = True
    native.hidden = True
    with pytest.raises(PurgeOutcomeUnknown):
        service.commit_purge(preview, preview.confirmation, OWNER)
    native.hidden = False
    restarted = adapter(native, request, port.native_preview)
    result = OwnerScopedPurgeCoordinator(restarted).recover_purge(preview, preview.confirmation)
    assert result.recovered and result.deleted == preview.affected
    assert native.commits == 1 and restarted.native_receipt == native.saved
    assert native.saved
    native.saved["counts"]["aliases"] = 1
    with pytest.raises(PurgeAuthorityIntegrityFailure):
        adapter(native, request, port.native_preview).recover_purge(OWNER, target, preview.purge_id)


def test_reservation_is_exclusive_to_world_with_no_head_or_native_data():
    request = reservation()
    for invalid in (
        dict(request, expected_revision_id="rev:head"),
        dict(request, absent_provisioning_id=" "),
        dict(request, target_kind="entity"),
        dict(request, target_id="different"),
    ):
        with pytest.raises(ValueError):
            adapter(Fixture(), invalid)
    active = intent("world")
    with pytest.raises(PurgeAuthorityIntegrityFailure):
        adapter(Fixture(), active, seal(active, impact(request)))
    for key in ("counts", "protected_shared"):
        stored = seal(request, impact(request))
        stored[key]["aliases"] = 1
        del stored["preview_sha256"]
        stored["preview_sha256"] = canonical_sha256(stored)
        with pytest.raises(PurgeAuthorityIntegrityFailure):
            adapter(Fixture(), request, stored)


class SettlementFixture(Fixture):
    def __init__(self):
        super().__init__()
        self.outcome = None

    def cancel(self, *, request, preview_sha256, purge_id):
        self.calls.append("cancel")
        if self.saved:
            self.outcome = {"status": "committed", "receipt": self.saved}
        else:
            self.outcome = {
                "status": "cancelled",
                "cancellation": {
                    "schema_version": "dm_deletion_cancellation_v1",
                    "purge_id": purge_id,
                    "operation_id": request["operation_id"],
                    "request_sha256": canonical_sha256(request),
                    "preview_sha256": preview_sha256,
                },
            }
        if self.lost_response:
            raise TimeoutError
        return deepcopy(self.outcome)

    def decision(self, *, request, preview_sha256, purge_id):
        self.calls.append("decision")
        assert preview_sha256 == seal(request, impact(request))["preview_sha256"]
        return None if self.hidden else deepcopy(self.outcome)


@pytest.mark.parametrize("kind", ["world", "entity", "assertion", "pdf_revision", "reserved"])
def test_lost_cancellation_and_independent_read(kind):
    native = SettlementFixture()
    request = reservation() if kind == "reserved" else intent(kind)
    port = adapter(native, request)
    service = OwnerScopedPurgeCoordinator(port)
    review = query(request)
    if kind == "reserved":
        review = PurgePreviewRequest(
            OWNER, ReservedWorldPurgeTarget(request["space_id"], request["absent_provisioning_id"])
        )
    preview = service.preview_purge(review)
    args = preview, preview.confirmation
    assert service.purge_decision(*args) is None
    native.lost_response = True
    with pytest.raises(PurgeOutcomeUnknown):
        service.cancel_purge(*args)
    assert native.calls == ["preview", "decision", "cancel"]
    native.lost_response = False
    reopened = adapter(native, request, port.native_preview)
    recovered = OwnerScopedPurgeCoordinator(reopened)
    decision = recovered.purge_decision(*args)
    assert isinstance(decision, VerifiedPurgeCancellation)
    assert decision.request_sha256 == canonical_sha256(request)
    assert decision.operation_id == request["operation_id"]
    assert decision.purge_id == preview.purge_id
    assert decision == recovered.cancel_purge(*args)
    assert native.calls[-3:] == ["decision", "cancel", "decision"]
    assert decision.target == review.target
    with pytest.raises(PurgeVersionConflict, match="cancelled"):
        recovered.commit_purge(*args, OWNER)
    assert "confirm" not in native.calls
    assert native.commits == 0 and reopened.native_receipt is None


def test_cancel_after_confirmation_returns_verified_original_child():
    native = SettlementFixture()
    service, port, preview = prepare(native)
    args = preview, preview.confirmation
    original = service.commit_purge(*args, OWNER)
    assert service.cancel_purge(*args) == replace(original, recovered=True)
    assert native.calls[-2:] == ["cancel", "decision"]
    assert port.native_receipt == native.saved
    native.outcome["receipt"]["result_revision_id"] = "rev:other"
    with pytest.raises(PurgeAuthorityIntegrityFailure):
        service.purge_decision(*args)
    assert port.native_receipt is None


@pytest.mark.parametrize(
    "field",
    ["schema_version", "purge_id", "operation_id", "request_sha256", "preview_sha256", "extra"],
)
def test_cancellation_rejects_any_changed_proof(field):
    native = SettlementFixture()
    service, port, preview = prepare(native)
    args = preview, preview.confirmation
    service.cancel_purge(*args)
    native.outcome["cancellation"][field] = "a" * 64
    with pytest.raises(PurgeAuthorityIntegrityFailure):
        service.purge_decision(*args)
    assert port.native_receipt is None


def test_cancellation_requires_exact_confirmation_and_independent_decision():
    native = SettlementFixture()
    service, port, preview = prepare(native)
    for method in (service.cancel_purge, service.purge_decision):
        with pytest.raises(PurgeConfirmationMismatch):
            method(preview, "wrong")
    assert native.calls == ["preview"]
    native.hidden = True
    with pytest.raises(PurgeOutcomeUnknown):
        service.cancel_purge(preview, preview.confirmation)
    assert native.calls[-2:] == ["cancel", "decision"]
    assert port.native_receipt is None


def test_contradictory_outcomes_never_authorize_cleanup():
    native = SettlementFixture()
    service, port, preview = prepare(native)
    args = preview, preview.confirmation
    service.cancel_purge(*args)
    native.confirm(
        request=intent(),
        preview_sha256=preview.authority_version,
        confirmed=True,
        purge_id=preview.purge_id,
    )
    native.outcome = {"status": "committed", "receipt": native.saved}
    with pytest.raises(PurgeAuthorityIntegrityFailure):
        service.purge_decision(*args)
    assert port.native_receipt is None
    reopened = adapter(native, intent(), port.native_preview)
    recovered = OwnerScopedPurgeCoordinator(reopened)
    assert recovered.purge_decision(*args).recovered
    native.saved = None
    with pytest.raises(PurgeAuthorityIntegrityFailure):
        recovered.cancel_purge(*args)
    assert reopened.native_receipt is None
