"""Bind one authenticated WorldKeeper purge to one guarded DungeonMind operation."""

from __future__ import annotations

import re
from collections.abc import Callable
from copy import deepcopy
from typing import Any, Protocol
from uuid import UUID

from dungeonmind.domain.canonical import canonical_sha256
from dungeonmind.domain.errors import (
    DungeonMindError,
    PersistenceIntegrityError,
    PersistenceUnavailableError,
)

from worldkeeper.application.purge import (
    GraphObjectPurgeTarget,
    NativePdfSourceRevisionPurgeTarget,
    PurgeAuthorityIntegrityFailure,
    PurgeAuthorityPreview,
    PurgeAuthorityResult,
    PurgeAuthorityUnavailable,
    PurgeBlocked,
    PurgeBlocker,
    PurgeCommand,
    PurgeConfirmationMismatch,
    PurgeCounts,
    PurgePreviewRequest,
    PurgeTarget,
    PurgeVersionConflict,
    ReservedWorldPurgeTarget,
    VerifiedPurgeCancellation,
    WorldPurgeTarget,
    _preview_digest,
)

_CONFLICTS = {"stale_revision", "stale_binding", "stale_preview", "stale_pdf", "operation_conflict"}
_BLOCKERS = {
    "shared_source_proof",
    "shared_or_busy",
    "external_authority",
    "unsupported_dependency",
    "dependent_citations",
    "dependent_revisions",
    "graph_evidence",
    "publication_dependency",
    "shared_source_bytes",
    "dependency_inventory_required",
}
_Wire = dict[str, Any]
_REQUEST = {
    "operation_id",
    "owner_subject",
    "managed_world_id",
    "space_id",
    "binding_version",
    "catalog_revision",
    "inventory_sha256",
    "expected_revision_id",
    "target_kind",
    "target_id",
}
_COUNTS = {
    "entities",
    "assertions",
    "aliases",
    "evidence",
    "revisions",
    "native_sources",
    "pdf_sources",
    "pdf_bytes",
    "affected_rows",
    "receipts",
    "publications",
}
_PREVIEW = {
    "schema_version",
    "protected_shared",
    "request",
    "counts",
    "state_sha256",
    "preview_sha256",
}
_RECEIPT = {
    "schema_version",
    "request_sha256",
    "preview_sha256",
    "counts",
    "result_revision_id",
    "protected_shared",
    "purge_id",
}


class DeletionAuthority(Protocol):
    """Guarded native deletion port. Receipt reads must never initiate a deletion."""

    def preview(self, *, request: _Wire) -> _Wire: ...

    def confirm(
        self, *, request: _Wire, preview_sha256: str, purge_id: str, confirmed: bool
    ) -> _Wire: ...

    def receipt(self, *, request: _Wire, preview_sha256: str, purge_id: str) -> _Wire | None: ...

    def cancel(self, *, request: _Wire, preview_sha256: str, purge_id: str) -> _Wire: ...

    def decision(self, *, request: _Wire, preview_sha256: str, purge_id: str) -> _Wire | None: ...


def _record(value: object, keys: set[str]) -> _Wire:
    if type(value) is not dict or value.keys() != keys or any(type(k) is not str for k in value):
        raise ValueError("invalid deletion record shape")
    return value.copy()


def _identifier(value: object) -> bool:
    return (
        type(value) is str
        and bool(value)
        and value == value.strip()
        and all(ord(c) >= 32 for c in value)
    )


def _digest(value: object) -> bool:
    return type(value) is str and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def _request(value: object, actor: str) -> _Wire:
    is_pdf = type(value) is dict and value.get("target_kind") == "pdf_revision"
    keys = _REQUEST | {"content_sha256"} if is_pdf else _REQUEST
    if (
        type(value) is dict
        and value.get("target_kind") == "world"
        and "absent_provisioning_id" in value
    ):
        keys = (_REQUEST - {"expected_revision_id"}) | {"absent_provisioning_id"}
    request = _record(value, keys)
    if is_pdf and not _digest(request["content_sha256"]):
        raise ValueError("invalid PDF content digest")
    if (
        not _identifier(actor)
        or type(request["owner_subject"]) is not str
        or actor != request["owner_subject"]
        or any(ord(c) < 33 for c in actor)
    ):
        raise PermissionError("exact authenticated World owner required")
    for key in keys - {"binding_version", "catalog_revision"}:
        if not _identifier(request[key]):
            raise ValueError("invalid deletion identity")
    for key in ("binding_version", "catalog_revision"):
        if type(request[key]) is not int or request[key] <= 0:
            raise ValueError("invalid deletion version")
    operation_id = request["operation_id"]
    if str(UUID(operation_id)) != operation_id or not _digest(request["inventory_sha256"]):
        raise ValueError("invalid deletion operation or inventory")
    if request["target_kind"] not in {"world", "entity", "assertion", "pdf_revision"} or (
        request["target_kind"] == "world" and request["target_id"] != request["space_id"]
    ):
        raise ValueError("invalid deletion target")
    return request


def _counts(value: object, kind: str | None = None) -> _Wire:
    counts = _record(value, _COUNTS)
    if any(type(n) is not int or n < 0 for n in counts.values()):
        raise ValueError("invalid deletion counts")
    if counts["publications"] > counts["receipts"] or bool(counts["pdf_sources"]) != bool(
        counts["pdf_bytes"]
    ):
        raise ValueError("inconsistent deletion counts")
    if kind is None:
        return counts
    if kind == "pdf_revision":
        if (
            counts["pdf_sources"] != 1
            or counts["pdf_bytes"] <= 0
            or counts["affected_rows"] != 1
            or any(counts[k] for k in _COUNTS - {"pdf_sources", "pdf_bytes", "affected_rows"})
        ):
            raise ValueError("deletion exceeds the reviewed PDF revision")
        return counts
    if not counts["revisions"] or not counts["affected_rows"]:
        raise ValueError("empty deletion impact")
    if kind != "world" and (
        counts["native_sources"]
        or counts["pdf_sources"]
        or counts["pdf_bytes"]
        or counts["evidence"]
        or counts["receipts"]
        or counts["publications"]
        or (kind == "entity" and counts["entities"] != 1)
        or (
            kind == "assertion"
            and (counts["entities"] or counts["aliases"] or counts["assertions"] != 1)
        )
    ):
        raise ValueError("deletion exceeds the reviewed object scope")
    return counts


def _preview(value: object, actor: str) -> _Wire:
    preview = _record(value, _PREVIEW)
    request = preview["request"] = _request(preview["request"], actor)
    reserved = "absent_provisioning_id" in request
    preview["counts"] = _counts(preview["counts"], None if reserved else request["target_kind"])
    preview["protected_shared"] = _counts(preview["protected_shared"])
    if reserved and (any(preview["counts"].values()) or any(preview["protected_shared"].values())):
        raise ValueError("reservation cannot include native data")
    digest = preview.pop("preview_sha256")
    if (
        type(preview["schema_version"]) is not str
        or preview["schema_version"] != "dm_deletion_preview_v1"
        or not _digest(preview["state_sha256"])
        or not _digest(digest)
        or digest != canonical_sha256(preview)
    ):
        raise ValueError("invalid deletion preview")
    return {**preview, "preview_sha256": digest}


def _verify_receipt(value: object, preview: _Wire, purge_id: str) -> _Wire:
    request = preview["request"]
    kind = request["target_kind"]
    try:
        receipt = _record(value, _RECEIPT)
        # Both count records must exactly match the scope-checked preview below.
        receipt["counts"] = _counts(receipt["counts"])
        receipt["protected_shared"] = _counts(receipt["protected_shared"])
    except ValueError as exc:
        raise PurgeAuthorityIntegrityFailure("invalid deletion receipt") from exc
    revision = receipt["result_revision_id"]
    if (
        type(receipt["schema_version"]) is not str
        or receipt["schema_version"] != "dm_deletion_receipt_v1"
        or not _digest(receipt["request_sha256"])
        or receipt["request_sha256"] != canonical_sha256(request)
        or not _digest(receipt["preview_sha256"])
        or receipt["preview_sha256"] != preview["preview_sha256"]
        or type(receipt["purge_id"]) is not str
        or receipt["purge_id"] != purge_id
        or receipt["counts"] != preview["counts"]
        or receipt["protected_shared"] != preview["protected_shared"]
        or (kind == "world" and revision is not None)
        or (
            kind == "pdf_revision"
            and (not _identifier(revision) or revision != request["expected_revision_id"])
        )
        or (
            kind in {"entity", "assertion"}
            and (not _identifier(revision) or revision == request["expected_revision_id"])
        )
    ):
        raise PurgeAuthorityIntegrityFailure("deletion receipt does not match the reviewed change")
    return receipt


def _project(counts: _Wire) -> PurgeCounts:
    return PurgeCounts(
        objects=counts["entities"],
        assertions=counts["assertions"],
        evidence_refs=counts["evidence"],
        receipts=counts["receipts"],
        source_records=counts["native_sources"] + counts["pdf_sources"],
        revisions=counts["revisions"],
        source_bytes=counts["pdf_bytes"],
        publications=counts["publications"],
    )


def _refusal(exc: Exception) -> str | None:
    if isinstance(exc, DungeonMindError) and exc.code == "deletion_refused":
        return str(exc.details.get("reason", "unavailable"))
    return None


def _blockers(exc: Exception) -> tuple[PurgeBlocker, ...]:
    reason = _refusal(exc)
    if reason is None or reason not in _BLOCKERS or not isinstance(exc, DungeonMindError):
        return ()
    raw = exc.details.get("blockers")
    if raw is None:
        return (PurgeBlocker(reason, 1),)
    if (
        type(raw) is not dict
        or not raw
        or any(
            type(code) is not str or code not in _BLOCKERS or type(n) is not int or n < 1
            for code, n in raw.items()
        )
    ):
        raise PurgeAuthorityIntegrityFailure("invalid dependency blockers") from exc
    return tuple(PurgeBlocker(code, n) for code, n in sorted(raw.items()))


class DungeonMindPurgeAuthority:
    """One request only. The injected authority checks Buddy's lock on every call.

    Retain native_preview in the caller's private journal, alongside the reviewed
    PurgePreview. Supply the stored value to resume safely after a lost response.
    The trusted host's pin_receipt_sha256(purge_id, digest) must atomically
    return the first digest recorded for this operation, never replace it.
    """

    def __init__(
        self,
        *,
        authority: DeletionAuthority,
        actor_subject: str,
        request: _Wire,
        native_preview: _Wire | None = None,
        pin_receipt_sha256: Callable[[str, str], str] | None = None,
    ) -> None:
        self._authority = authority
        self._request = _request(request, actor_subject)
        self._actor = actor_subject
        space = self._request["space_id"]
        if "absent_provisioning_id" in self._request:
            self._target = ReservedWorldPurgeTarget(space, self._request["absent_provisioning_id"])
        elif self._request["target_kind"] == "world":
            self._target = WorldPurgeTarget(space)
        elif self._request["target_kind"] == "pdf_revision":
            self._target = NativePdfSourceRevisionPurgeTarget(space, self._request["target_id"])
        else:
            self._target = GraphObjectPurgeTarget(space, self._request["target_id"])
        self._reviewed = self._validate(native_preview) if native_preview is not None else None
        self._pin_receipt_sha256 = pin_receipt_sha256
        self._expected_receipt_sha256: str | None = None
        self._receipt: _Wire | None = None
        self._cancelled = False

    @property
    def native_preview(self) -> _Wire | None:
        return deepcopy(self._reviewed)

    @property
    def native_receipt(self) -> _Wire | None:
        """Only an independently read, matching receipt can authorize cleanup."""
        return deepcopy(self._receipt)

    def _validate(self, raw: _Wire) -> _Wire:
        try:
            native = _preview(raw, self._actor)
        except (ValueError, PermissionError) as exc:
            raise PurgeAuthorityIntegrityFailure("invalid native purge preview") from exc
        if native["request"] != self._request:
            raise PurgeAuthorityIntegrityFailure("native preview changed the deletion request")
        return native

    def _witness(self, reviewed: _Wire) -> PurgeAuthorityPreview:
        return PurgeAuthorityPreview(
            owner_id=self._actor,
            target=self._target,
            authority_version=reviewed["preview_sha256"],
            affected=_project(reviewed["counts"]),
            protected_shared=_project(reviewed["protected_shared"]),
        )

    def preview_purge(self, request: PurgePreviewRequest) -> PurgeAuthorityPreview:
        if request.owner_id != self._actor or request.target != self._target:
            raise PermissionError("purge scope differs from the authenticated request")
        if self._expected_receipt_sha256 is not None:
            raise PurgeVersionConflict("recover the acknowledged operation")
        self._reviewed = self._receipt = None
        try:
            raw = self._authority.preview(request=self._request.copy())
        except DungeonMindError as exc:
            reason = _refusal(exc)
            if blockers := _blockers(exc):
                counts = {item.code: item.count for item in blockers}
                return PurgeAuthorityPreview(
                    protected_shared=PurgeCounts(
                        citations=counts.get("dependent_citations", 0),
                        revisions=counts.get("dependent_revisions", 0),
                        publications=counts.get("publication_dependency", 0),
                        evidence_refs=counts.get("graph_evidence", 0),
                    ),
                    owner_id=self._actor,
                    target=self._target,
                    affected=PurgeCounts(),
                    authority_version="blocked:" + canonical_sha256(self._request),
                    blockers=blockers,
                )
            if reason in _CONFLICTS:
                raise PurgeVersionConflict(reason) from exc
            raise
        self._reviewed = self._validate(raw)
        return self._witness(self._reviewed)

    def _bound(self, owner_id: str, target: PurgeTarget, purge_id: str) -> _Wire:
        self._receipt = None
        reviewed = self._reviewed
        if reviewed is None or owner_id != self._actor or target != self._target:
            raise PurgeConfirmationMismatch(
                "exact authenticated owner, target and native preview required"
            )
        if purge_id != "purge:" + _preview_digest(self._witness(reviewed)):
            raise PurgeConfirmationMismatch("purge ID does not match native preview")
        return reviewed

    def commit_purge(self, command: PurgeCommand) -> PurgeAuthorityResult:
        reviewed = self._bound(command.owner_id, command.target, command.purge_id)
        if (
            command.confirmed_by != self._actor
            or command.expected_authority_version != reviewed["preview_sha256"]
            or "purge:" + command.expected_preview_digest != command.purge_id
        ):
            raise PurgeConfirmationMismatch("command does not confirm the reviewed purge")
        if self._cancelled:
            raise PurgeVersionConflict("cancelled")
        try:
            raw = self._authority.confirm(
                request=self._request.copy(),
                preview_sha256=command.expected_authority_version,
                purge_id=command.purge_id,
                confirmed=True,
            )
        except PersistenceIntegrityError as exc:
            raise PurgeAuthorityIntegrityFailure("corrupt native purge evidence") from exc
        except (ConnectionError, TimeoutError, PersistenceUnavailableError) as exc:
            raise PurgeAuthorityUnavailable("check the same purge receipt") from exc
        except DungeonMindError as exc:
            reason = _refusal(exc)
            if reason in _CONFLICTS:
                raise PurgeVersionConflict(reason) from exc
            if blockers := _blockers(exc):
                raise PurgeBlocked(blockers) from exc
            raise

        self._verify_and_bind(raw, reviewed, command.purge_id)
        stored = self._read(reviewed, command.purge_id)
        if stored is None:
            raise PurgeAuthorityUnavailable("missing durable purge receipt")
        return self._result(stored)

    def recover_purge(
        self, owner_id: str, target: PurgeTarget, purge_id: str
    ) -> PurgeAuthorityResult | None:
        reviewed = self._bound(owner_id, target, purge_id)
        stored = self._read(reviewed, purge_id)
        return None if stored is None else self._result(stored)

    def cancel_purge(
        self, owner_id: str, target: PurgeTarget, purge_id: str
    ) -> PurgeAuthorityResult | VerifiedPurgeCancellation:
        reviewed = self._bound(owner_id, target, purge_id)
        acknowledged = self._settlement(reviewed, purge_id, cancel=True)
        stored = self._settlement(reviewed, purge_id, cancel=False)
        if stored is None:
            raise PurgeAuthorityUnavailable("missing durable decision")
        if stored != acknowledged:
            raise PurgeAuthorityIntegrityFailure("purge decision changed")
        return self._result(stored) if isinstance(stored, dict) else stored

    def purge_decision(
        self, owner_id: str, target: PurgeTarget, purge_id: str
    ) -> PurgeAuthorityResult | VerifiedPurgeCancellation | None:
        reviewed = self._bound(owner_id, target, purge_id)
        result = self._settlement(reviewed, purge_id, cancel=False)
        if isinstance(result, dict):
            return self._result(result)
        return result

    def _settlement(
        self, reviewed: _Wire, purge_id: str, *, cancel: bool
    ) -> _Wire | VerifiedPurgeCancellation | None:
        call = self._authority.cancel if cancel else self._authority.decision
        try:
            raw = call(
                request=self._request.copy(),
                preview_sha256=reviewed["preview_sha256"],
                purge_id=purge_id,
            )
        except PersistenceIntegrityError as exc:
            raise PurgeAuthorityIntegrityFailure("corrupt purge decision") from exc
        except (ConnectionError, TimeoutError, PersistenceUnavailableError) as exc:
            raise PurgeAuthorityUnavailable("check the original decision") from exc
        except DungeonMindError as exc:
            if _refusal(exc) == "operation_conflict":
                raise PurgeAuthorityIntegrityFailure("conflicting purge decision") from exc
            raise
        if raw is None:
            if cancel or self._cancelled or self._expected_receipt_sha256 is not None:
                raise PurgeAuthorityUnavailable("missing purge decision")
            return None
        try:
            if type(raw) is not dict or type(raw.get("status")) is not str:
                raise ValueError
            if raw["status"] == "committed":
                receipt = _record(raw, {"status", "receipt"})["receipt"]
                return self._verify_and_bind(receipt, reviewed, purge_id)
            expected = {
                "schema_version": "dm_deletion_cancellation_v1",
                "operation_id": self._request["operation_id"],
                "purge_id": purge_id,
                "request_sha256": canonical_sha256(self._request),
                "preview_sha256": reviewed["preview_sha256"],
            }
            proof = _record(_record(raw, {"status", "cancellation"})["cancellation"], set(expected))
            if (
                raw["status"] != "cancelled"
                or any(type(v) is not str for v in proof.values())
                or proof != expected
                or self._expected_receipt_sha256 is not None
            ):
                raise ValueError
        except ValueError as exc:
            raise PurgeAuthorityIntegrityFailure("invalid purge decision") from exc
        self._cancelled = True
        return VerifiedPurgeCancellation(
            purge_id=purge_id,
            owner_id=self._actor,
            target=self._target,
            operation_id=proof["operation_id"],
            request_sha256=proof["request_sha256"],
            preview_sha256=proof["preview_sha256"],
        )

    def _read(self, reviewed: _Wire, purge_id: str) -> _Wire | None:
        try:
            raw = self._authority.receipt(
                request=self._request.copy(),
                preview_sha256=reviewed["preview_sha256"],
                purge_id=purge_id,
            )
        except PersistenceIntegrityError as exc:
            raise PurgeAuthorityIntegrityFailure("corrupt durable purge receipt") from exc
        except (ConnectionError, TimeoutError, PersistenceUnavailableError) as exc:
            raise PurgeAuthorityUnavailable("purge receipt unavailable") from exc
        except DungeonMindError as exc:
            if _refusal(exc) == "operation_conflict":
                raise PurgeAuthorityIntegrityFailure("conflicting durable purge receipt") from exc
            raise
        return None if raw is None else self._verify_and_bind(raw, reviewed, purge_id)

    def _verify_and_bind(self, raw: _Wire, reviewed: _Wire, purge_id: str) -> _Wire:
        # A graph child is allocated during confirmation. Even a valid-looking
        # second receipt must agree with the first child we observed.
        if self._cancelled:
            raise PurgeAuthorityIntegrityFailure("receipt contradicts cancellation")
        receipt = _verify_receipt(raw, reviewed, purge_id)
        digest = canonical_sha256(receipt)
        if self._expected_receipt_sha256 is None:
            self._expected_receipt_sha256 = digest
        elif self._expected_receipt_sha256 != digest:
            raise PurgeAuthorityIntegrityFailure("native purge receipt changed")
        if self._pin_receipt_sha256 is not None:
            pinned = self._pin_receipt_sha256(purge_id, digest)
            if not _digest(pinned) or pinned != digest:
                raise PurgeAuthorityIntegrityFailure("purge receipt conflicts with host journal")
            self._pin_receipt_sha256 = None
        return receipt

    def _result(self, receipt: _Wire) -> PurgeAuthorityResult:
        self._receipt = receipt
        return PurgeAuthorityResult(
            purge_id=receipt["purge_id"],
            owner_id=self._actor,
            target=self._target,
            status="completed",
            authority_version_before=receipt["preview_sha256"],
            authority_version_after=(
                canonical_sha256(receipt)
                if self._request["target_kind"] in {"world", "pdf_revision"}
                else receipt["result_revision_id"]
            ),
            deleted=_project(receipt["counts"]),
            protected_shared=_project(receipt["protected_shared"]),
            shared_data_preserved=True,
        )
