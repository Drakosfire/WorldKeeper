"""Owner-scoped, transport-neutral permanent purge coordination."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Literal, Protocol, TypeAlias


def _required(value: str, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be nonblank")
    return value


def _nonnegative(value: int, field: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise ValueError(f"{field} must be a nonnegative integer")
    return value


@dataclass(frozen=True, slots=True)
class GraphObjectPurgeTarget:
    space_id: str
    durable_object_id: str

    def __post_init__(self) -> None:
        _required(self.space_id, "space_id")
        _required(self.durable_object_id, "durable_object_id")


@dataclass(frozen=True, slots=True)
class NativePdfSourceRevisionPurgeTarget:
    space_id: str
    source_revision_id: str

    def __post_init__(self) -> None:
        _required(self.space_id, "space_id")
        _required(self.source_revision_id, "source_revision_id")


@dataclass(frozen=True, slots=True)
class WorldPurgeTarget:
    space_id: str

    def __post_init__(self) -> None:
        _required(self.space_id, "space_id")


PurgeTarget: TypeAlias = (
    GraphObjectPurgeTarget
    | NativePdfSourceRevisionPurgeTarget
    | WorldPurgeTarget
)


@dataclass(frozen=True, slots=True)
class PurgeCounts:
    objects: int = 0
    assertions: int = 0
    evidence_refs: int = 0
    source_records: int = 0
    source_bytes: int = 0
    citations: int = 0
    publications: int = 0
    revisions: int = 0
    receipts: int = 0

    def __post_init__(self) -> None:
        for field in (
            "objects",
            "assertions",
            "evidence_refs",
            "source_records",
            "source_bytes",
            "citations",
            "publications",
            "revisions",
            "receipts",
        ):
            _nonnegative(getattr(self, field), field)

    def is_zero(self) -> bool:
        return not any(
            (
                self.objects,
                self.assertions,
                self.evidence_refs,
                self.source_records,
                self.source_bytes,
                self.citations,
                self.publications,
                self.revisions,
                self.receipts,
            )
        )


@dataclass(frozen=True, slots=True)
class PurgeBlocker:
    code: str
    count: int
    detail: str = ""

    def __post_init__(self) -> None:
        _required(self.code, "blocker code")
        if self.count <= 0:
            raise ValueError("blocker count must be positive")


@dataclass(frozen=True, slots=True)
class PurgePreviewRequest:
    owner_id: str
    target: PurgeTarget

    def __post_init__(self) -> None:
        _required(self.owner_id, "owner_id")


@dataclass(frozen=True, slots=True)
class PurgeAuthorityPreview:
    owner_id: str
    target: PurgeTarget
    authority_version: str
    affected: PurgeCounts
    protected_shared: PurgeCounts = PurgeCounts()
    blockers: tuple[PurgeBlocker, ...] = ()


@dataclass(frozen=True, slots=True)
class PurgePreview:
    owner_id: str
    target: PurgeTarget
    authority_version: str
    affected: PurgeCounts
    protected_shared: PurgeCounts
    blockers: tuple[PurgeBlocker, ...]
    purge_id: str
    confirmation: str

    @property
    def eligible(self) -> bool:
        return not self.blockers


@dataclass(frozen=True, slots=True)
class PurgeCommand:
    purge_id: str
    owner_id: str
    target: PurgeTarget
    expected_authority_version: str
    expected_preview_digest: str
    confirmed_by: str


@dataclass(frozen=True, slots=True)
class PurgeAuthorityResult:
    purge_id: str
    owner_id: str
    target: PurgeTarget
    status: Literal["completed", "partial"]
    authority_version_before: str
    authority_version_after: str
    deleted: PurgeCounts
    protected_shared: PurgeCounts
    remaining: PurgeCounts = PurgeCounts()
    shared_data_preserved: bool = True


@dataclass(frozen=True, slots=True)
class VerifiedPurgeResult:
    purge_id: str
    owner_id: str
    target: PurgeTarget
    authority_version_before: str
    authority_version_after: str
    deleted: PurgeCounts
    protected_shared: PurgeCounts
    recovered: bool = False


class PurgeAuthorityUnavailable(RuntimeError):
    """The authority could not return a definitive commit result."""


class PurgeVersionConflict(RuntimeError):
    """The exact authority version reviewed by the user is no longer current."""


class PurgeAuthorityIntegrityFailure(RuntimeError):
    """The durable authority returned an incoherent purge witness."""


class PurgeConfirmationMismatch(ValueError):
    """The caller did not confirm the exact preview being committed."""


class PurgeBlocked(RuntimeError):
    """The preview contains blockers and cannot be committed."""

    def __init__(self, blockers: tuple[PurgeBlocker, ...]) -> None:
        super().__init__("purge is blocked")
        self.blockers = blockers


class PurgePartialFailure(RuntimeError):
    """Durable authority reports a partially applied, safely retryable purge."""

    retry_safe = True

    def __init__(self, result: PurgeAuthorityResult) -> None:
        super().__init__("purge is partially applied; retry the same confirmed preview")
        self.result = result


class PurgeOutcomeUnknown(RuntimeError):
    """No durable terminal or partial outcome could be recovered."""

    retry_safe = True

    def __init__(self, purge_id: str) -> None:
        super().__init__("purge outcome is unknown")
        self.purge_id = purge_id


class OwnerScopedPurgeAuthority(Protocol):
    """Durable owner of purge preview, idempotency, execution, and recovery."""

    def preview_purge(self, request: PurgePreviewRequest) -> PurgeAuthorityPreview: ...

    def commit_purge(self, command: PurgeCommand) -> PurgeAuthorityResult: ...

    def recover_purge(
        self,
        owner_id: str,
        target: PurgeTarget,
        purge_id: str,
    ) -> PurgeAuthorityResult | None: ...


class WorldPurgeService(Protocol):
    """Preview, explicitly confirm, and recover one owner-scoped permanent purge."""

    def preview_purge(self, request: PurgePreviewRequest) -> PurgePreview: ...

    def commit_purge(
        self,
        preview: PurgePreview,
        confirmation: str,
        confirmed_by: str,
    ) -> VerifiedPurgeResult: ...

    def recover_purge(
        self,
        preview: PurgePreview,
        confirmation: str,
    ) -> VerifiedPurgeResult: ...


def _counts_payload(value: PurgeCounts) -> dict[str, int]:
    return {
        "objects": value.objects,
        "assertions": value.assertions,
        "evidence_refs": value.evidence_refs,
        "source_records": value.source_records,
        "source_bytes": value.source_bytes,
        "citations": value.citations,
        "publications": value.publications,
        "revisions": value.revisions,
        "receipts": value.receipts,
    }



def _add_counts(left: PurgeCounts, right: PurgeCounts) -> PurgeCounts:
    return PurgeCounts(
        objects=left.objects + right.objects,
        assertions=left.assertions + right.assertions,
        evidence_refs=left.evidence_refs + right.evidence_refs,
        source_records=left.source_records + right.source_records,
        source_bytes=left.source_bytes + right.source_bytes,
        citations=left.citations + right.citations,
        publications=left.publications + right.publications,
        revisions=left.revisions + right.revisions,
        receipts=left.receipts + right.receipts,
    )


def _target_payload(target: PurgeTarget) -> dict[str, str]:
    if isinstance(target, GraphObjectPurgeTarget):
        return {
            "kind": "graph_object",
            "space_id": target.space_id,
            "durable_object_id": target.durable_object_id,
        }
    if isinstance(target, NativePdfSourceRevisionPurgeTarget):
        return {
            "kind": "native_pdf_source_revision",
            "space_id": target.space_id,
            "source_revision_id": target.source_revision_id,
        }
    return {"kind": "world", "space_id": target.space_id}


def _blocker_payload(value: PurgeBlocker) -> dict[str, object]:
    return {"code": value.code, "count": value.count, "detail": value.detail}


def _preview_payload(
    *,
    owner_id: str,
    target: PurgeTarget,
    authority_version: str,
    affected: PurgeCounts,
    protected_shared: PurgeCounts,
    blockers: tuple[PurgeBlocker, ...],
) -> dict[str, object]:
    return {
        "schema": "wk_owner_scoped_purge_preview_v1",
        "owner_id": owner_id,
        "target": _target_payload(target),
        "authority_version": authority_version,
        "affected": _counts_payload(affected),
        "protected_shared": _counts_payload(protected_shared),
        "blockers": [_blocker_payload(item) for item in blockers],
    }


def _digest_payload(payload: dict[str, object]) -> str:
    encoded = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _preview_digest(preview: PurgePreview | PurgeAuthorityPreview) -> str:
    return _digest_payload(
        _preview_payload(
            owner_id=preview.owner_id,
            target=preview.target,
            authority_version=preview.authority_version,
            affected=preview.affected,
            protected_shared=preview.protected_shared,
            blockers=preview.blockers,
        )
    )


class OwnerScopedPurgeCoordinator:
    """Coordinate exact preview/confirm purge semantics without durable state."""

    def __init__(self, authority: OwnerScopedPurgeAuthority) -> None:
        self._authority = authority

    def preview_purge(self, request: PurgePreviewRequest) -> PurgePreview:
        witness = self._authority.preview_purge(request)
        self._validate_preview_witness(request, witness)
        payload = _preview_payload(
            owner_id=witness.owner_id,
            target=witness.target,
            authority_version=witness.authority_version,
            affected=witness.affected,
            protected_shared=witness.protected_shared,
            blockers=witness.blockers,
        )
        digest = _digest_payload(payload)
        return PurgePreview(
            owner_id=witness.owner_id,
            target=witness.target,
            authority_version=witness.authority_version,
            affected=witness.affected,
            protected_shared=witness.protected_shared,
            blockers=witness.blockers,
            purge_id=f"purge:{digest}",
            confirmation=hashlib.sha256(f"confirm:{digest}".encode()).hexdigest(),
        )

    def commit_purge(
        self,
        preview: PurgePreview,
        confirmation: str,
        confirmed_by: str,
    ) -> VerifiedPurgeResult:
        self._validate_confirmation(preview, confirmation)
        confirmer = _required(confirmed_by, "confirmed_by")
        if preview.blockers:
            raise PurgeBlocked(preview.blockers)
        command = PurgeCommand(
            purge_id=preview.purge_id,
            owner_id=preview.owner_id,
            target=preview.target,
            expected_authority_version=preview.authority_version,
            expected_preview_digest=_preview_digest(preview),
            confirmed_by=confirmer,
        )
        try:
            result = self._authority.commit_purge(command)
        except PurgeAuthorityUnavailable:
            try:
                recovered = self._authority.recover_purge(
                    preview.owner_id,
                    preview.target,
                    preview.purge_id,
                )
            except PurgeAuthorityUnavailable:
                raise PurgeOutcomeUnknown(preview.purge_id) from None
            if recovered is None:
                raise PurgeOutcomeUnknown(preview.purge_id) from None
            return self._reshape_result(preview, recovered, recovered=True)
        return self._reshape_result(preview, result, recovered=False)

    def recover_purge(
        self,
        preview: PurgePreview,
        confirmation: str,
    ) -> VerifiedPurgeResult:
        self._validate_confirmation(preview, confirmation)
        if preview.blockers:
            raise PurgeBlocked(preview.blockers)
        try:
            result = self._authority.recover_purge(
                preview.owner_id,
                preview.target,
                preview.purge_id,
            )
        except PurgeAuthorityUnavailable:
            raise PurgeOutcomeUnknown(preview.purge_id) from None
        if result is None:
            raise PurgeOutcomeUnknown(preview.purge_id)
        return self._reshape_result(preview, result, recovered=True)

    @staticmethod
    def _validate_preview_witness(
        request: PurgePreviewRequest,
        witness: PurgeAuthorityPreview,
    ) -> None:
        if witness.owner_id != request.owner_id or witness.target != request.target:
            raise PurgeAuthorityIntegrityFailure("purge preview scope mismatch")
        _required(witness.authority_version, "authority_version")
        seen: set[str] = set()
        for blocker in witness.blockers:
            if blocker.code in seen:
                raise PurgeAuthorityIntegrityFailure("duplicate purge blocker code")
            seen.add(blocker.code)

    @staticmethod
    def _validate_confirmation(preview: PurgePreview, confirmation: str) -> None:
        expected_digest = _preview_digest(preview)
        expected_purge_id = f"purge:{expected_digest}"
        expected_confirmation = hashlib.sha256(
            f"confirm:{expected_digest}".encode()
        ).hexdigest()
        if (
            preview.purge_id != expected_purge_id
            or preview.confirmation != expected_confirmation
            or confirmation != expected_confirmation
        ):
            raise PurgeConfirmationMismatch(
                "confirmation does not match exact purge preview"
            )

    @staticmethod
    def _reshape_result(
        preview: PurgePreview,
        result: PurgeAuthorityResult,
        *,
        recovered: bool,
    ) -> VerifiedPurgeResult:
        if (
            result.purge_id != preview.purge_id
            or result.owner_id != preview.owner_id
            or result.target != preview.target
            or result.authority_version_before != preview.authority_version
        ):
            raise PurgeAuthorityIntegrityFailure("purge result identity mismatch")
        if result.status not in ("completed", "partial"):
            raise PurgeAuthorityIntegrityFailure("unknown purge result status")
        _required(result.authority_version_after, "authority_version_after")
        if not result.shared_data_preserved:
            raise PurgeAuthorityIntegrityFailure(
                "shared-data preservation was not verified"
            )
        if result.protected_shared != preview.protected_shared:
            raise PurgeAuthorityIntegrityFailure("protected shared counts drifted")
        if result.status == "partial":
            if result.remaining.is_zero():
                raise PurgeAuthorityIntegrityFailure(
                    "partial purge reports no remaining work"
                )
            if _add_counts(result.deleted, result.remaining) != preview.affected:
                raise PurgeAuthorityIntegrityFailure(
                    "partial purge counts do not partition reviewed impact"
                )
            raise PurgePartialFailure(result)
        if not result.remaining.is_zero():
            raise PurgeAuthorityIntegrityFailure(
                "completed purge reports remaining work"
            )
        if result.deleted != preview.affected:
            raise PurgeAuthorityIntegrityFailure(
                "completed purge counts do not match reviewed impact"
            )
        return VerifiedPurgeResult(
            purge_id=result.purge_id,
            owner_id=result.owner_id,
            target=result.target,
            authority_version_before=result.authority_version_before,
            authority_version_after=_required(
                result.authority_version_after,
                "authority_version_after",
            ),
            deleted=result.deleted,
            protected_shared=result.protected_shared,
            recovered=recovered,
        )
