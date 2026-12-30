"""Immutable WorldKeeper contracts for WK-3 preparation."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal, TypeAlias

JsonAtom: TypeAlias = str | int | float | bool | None


@dataclass(frozen=True, slots=True)
class FrozenJsonArray:
    items: tuple[FrozenJson, ...]


@dataclass(frozen=True, slots=True)
class FrozenJsonObject:
    items: tuple[tuple[str, FrozenJson], ...]


FrozenJson: TypeAlias = JsonAtom | FrozenJsonArray | FrozenJsonObject


def freeze_json(value: object) -> FrozenJson:
    """Copy canonical JSON-compatible input into an immutable representation."""
    if isinstance(value, FrozenJsonArray | FrozenJsonObject):
        return value
    if value is None or isinstance(value, (str, int, bool)):
        return value
    if isinstance(value, float):
        if not value == value or value in (float("inf"), float("-inf")):
            raise ValueError("JSON numbers must be finite")
        return value
    if isinstance(value, list | tuple):
        return FrozenJsonArray(tuple(freeze_json(item) for item in value))
    if isinstance(value, dict):
        if any(not isinstance(key, str) for key in value):
            raise ValueError("JSON object keys must be strings")
        return FrozenJsonObject(
            tuple(sorted((key, freeze_json(item)) for key, item in value.items()))
        )
    raise ValueError("value must be canonical JSON-compatible data")


def thaw_json(value: FrozenJson) -> object:
    """Return an isolated JSON-compatible value for a downstream contract."""
    if isinstance(value, FrozenJsonArray):
        return [thaw_json(item) for item in value.items]
    if isinstance(value, FrozenJsonObject):
        return {key: thaw_json(item) for key, item in value.items}
    return value


@dataclass(frozen=True, slots=True)
class ScopeBinding:
    axis: str
    value: str


@dataclass(frozen=True, slots=True)
class Visibility:
    kind: str = "public"
    labels: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class TemporalScope:
    kind: str = "timeless"
    valid_from: datetime | None = None
    valid_until: datetime | None = None
    schema_term: str | None = None
    payload: FrozenJson | None = None

    def __post_init__(self) -> None:
        if self.payload is not None:
            object.__setattr__(self, "payload", freeze_json(self.payload))

    @classmethod
    def domain_ref(cls, schema_term: str, payload: object) -> TemporalScope:
        return cls(kind="domain_ref", schema_term=schema_term, payload=freeze_json(payload))


@dataclass(frozen=True, slots=True)
class DomainMetadata:
    schema_term: str
    payload: FrozenJson

    def __post_init__(self) -> None:
        object.__setattr__(self, "payload", freeze_json(self.payload))

    @classmethod
    def from_json(cls, schema_term: str, payload: object) -> DomainMetadata:
        return cls(schema_term=schema_term, payload=freeze_json(payload))


@dataclass(frozen=True, slots=True)
class AssertionMetadata:
    scope: tuple[ScopeBinding, ...]
    visibility: Visibility
    epistemic_basis: str
    claim_mode: str
    standing: str
    evidence_ref_ids: tuple[str, ...]
    temporal_scope: TemporalScope
    domain_metadata: tuple[DomainMetadata, ...] = ()


@dataclass(frozen=True, slots=True)
class AudienceAssertionMetadata:
    scope: tuple[ScopeBinding, ...]
    visibility: Visibility
    epistemic_basis: str
    claim_mode: str
    lifecycle: Literal["active", "retracted"]
    evidence_ref_ids: tuple[str, ...]
    temporal_scope: TemporalScope
    domain_metadata: tuple[DomainMetadata, ...] = ()


@dataclass(frozen=True, slots=True)
class LiteralFactValue:
    value: FrozenJson

    def __post_init__(self) -> None:
        object.__setattr__(self, "value", freeze_json(self.value))

    @classmethod
    def from_json(cls, value: object) -> LiteralFactValue:
        return cls(value=freeze_json(value))


@dataclass(frozen=True, slots=True)
class TermRefFactValue:
    term: str


FactValue: TypeAlias = LiteralFactValue | TermRefFactValue


@dataclass(frozen=True, slots=True)
class DurableObjectRef:
    durable_object_id: str


@dataclass(frozen=True, slots=True)
class ResultOf:
    client_op_id: str


EndpointRef: TypeAlias = DurableObjectRef | ResultOf


@dataclass(frozen=True, slots=True)
class CreateFact:
    client_op_id: str
    predicate: str
    value: FactValue
    metadata: AssertionMetadata | AudienceAssertionMetadata


@dataclass(frozen=True, slots=True)
class CreateObject:
    client_op_id: str
    facts: tuple[CreateFact, ...] = ()


@dataclass(frozen=True, slots=True)
class UseExisting:
    durable_object_id: str
    facts: tuple[CreateFact, ...] = ()


@dataclass(frozen=True, slots=True)
class CreateRelationship:
    client_op_id: str
    source: EndpointRef
    predicate: str
    target: EndpointRef
    metadata: AssertionMetadata | AudienceAssertionMetadata


WorldOperation: TypeAlias = CreateObject | UseExisting | CreateRelationship


@dataclass(frozen=True, slots=True)
class WorldChangeIntent:
    space_id: str
    producer: str
    operations: tuple[WorldOperation, ...]


@dataclass(frozen=True, slots=True)
class AuthorityRef:
    authority_id: str
    revision: str
    descriptor_sha256: str


@dataclass(frozen=True, slots=True)
class PreparedEvidenceWitness:
    evidence_ref_id: str
    source_artifact_id: str
    source_revision_id: str | None
    evidence_role: str
    locator: str | None
    uri: str | None
    source_locator: str | None
    line_ref: str | None
    source_span_ref_id: str | None


@dataclass(frozen=True, slots=True)
class ProspectiveHandle:
    client_op_id: str


@dataclass(frozen=True, slots=True)
class RecordParentProof:
    """Core's v2 parent and the verified evidence publication in the same space."""

    header_sha256: str
    source_publication_id: str
    source_command_sha256: str
    source_header_sha256: str

    def __post_init__(self) -> None:
        if (
            not isinstance(self.source_publication_id, str)
            or not self.source_publication_id.strip()
            or any(
                not isinstance(value, str) or not re.fullmatch("[0-9a-f]{64}", value)
                for value in (
                    self.header_sha256,
                    self.source_command_sha256,
                    self.source_header_sha256,
                )
            )
        ):
            raise ValueError("invalid record parent proof")


@dataclass(frozen=True, slots=True)
class DocumentPassageProof:
    """Primary admission and the complete reviewed document set at one parent."""

    space_id: str
    parent_revision_id: str
    parent_envelope_sha256: str
    admission_id: str
    admission_sha256: str
    source_epoch: int
    evidence_sha256: str

    def __post_init__(self) -> None:
        if (
            type(self.source_epoch) is not int
            or self.source_epoch < 1
            or any(
                not isinstance(value, str) or not value.strip()
                for value in (self.space_id, self.admission_id, self.parent_revision_id)
            )
            or any(
                not isinstance(value, str) or not re.fullmatch("[0-9a-f]{64}", value)
                for value in (
                    self.parent_envelope_sha256,
                    self.admission_sha256,
                    self.evidence_sha256,
                )
            )
        ):
            raise ValueError("invalid document passage proof")


@dataclass(frozen=True, slots=True)
class PdfPassageProof:
    """Reviewed regions and companion text at one exact parent."""

    space_id: str
    parent_revision_id: str
    parent_envelope_sha256: str
    selection_sha256: str
    source_epoch: int
    evidence_sha256: str

    def __post_init__(self) -> None:
        if (
            type(self.source_epoch) is not int
            or self.source_epoch < 1
            or any(
                not isinstance(value, str) or not value.strip()
                for value in (self.space_id, self.parent_revision_id)
            )
            or any(
                not isinstance(value, str) or not re.fullmatch("[0-9a-f]{64}", value)
                for value in (
                    self.parent_envelope_sha256,
                    self.selection_sha256,
                    self.evidence_sha256,
                )
            )
        ):
            raise ValueError("invalid PDF passage proof")


@dataclass(frozen=True, slots=True)
class ConvertedPassageProof:
    """Original admission and typed parent identity for a dependent record edit."""

    space_id: str
    publication_id: str
    parent_revision_id: str
    parent_envelope_sha256: str
    admission_sha256: str
    evidence_ref_id: str
    evidence_sha256: str
    source_epoch: int

    def __post_init__(self) -> None:
        if (
            type(self.source_epoch) is not int
            or self.source_epoch < 1
            or any(
                not isinstance(value, str) or not value.strip()
                for value in (
                    self.space_id,
                    self.publication_id,
                    self.parent_revision_id,
                    self.evidence_ref_id,
                )
            )
            or any(
                not isinstance(value, str) or not re.fullmatch("[0-9a-f]{64}", value)
                for value in (
                    self.parent_envelope_sha256,
                    self.admission_sha256,
                    self.evidence_sha256,
                )
            )
        ):
            raise ValueError("invalid converted passage proof")


@dataclass(frozen=True, slots=True)
class ConvertedExtensionProof(ConvertedPassageProof):
    """A distinct extension publication supplied the reviewed evidence."""

    extension_id: str
    extension_sha256: str

    def __post_init__(self) -> None:
        ConvertedPassageProof.__post_init__(self)
        if (
            not isinstance(self.extension_id, str)
            or not self.extension_id.strip()
            or self.extension_id == self.publication_id
            or not isinstance(self.extension_sha256, str)
            or not re.fullmatch("[0-9a-f]{64}", self.extension_sha256)
        ):
            raise ValueError("invalid converted extension proof")


@dataclass(frozen=True, slots=True)
class PreparedWorldChange:
    prepared_change_id: str
    dungeonmind_publication_id: str
    prepared_at: datetime
    space_id: str
    producer: str
    expected_parent_revision_id: str
    parent_graph_payload_sha256: str | None
    domain_contract_ref: AuthorityRef
    semantic_profile_ref: AuthorityRef
    evidence_witnesses: tuple[PreparedEvidenceWitness, ...]
    prepared_operations: tuple[WorldOperation, ...]
    prospective_handles: tuple[ProspectiveHandle, ...]
    compiled_plan_digest: str
    warnings: tuple[str, ...] = ()
    _domain_contract_json: str = field(repr=False, default="")
    _semantic_profile_json: str = field(repr=False, default="")
    record_parent: (
        RecordParentProof | ConvertedPassageProof | DocumentPassageProof | PdfPassageProof | None
    ) = None


@dataclass(frozen=True, slots=True)
class CommittedObjectResult:
    client_op_id: str
    durable_object_id: str


@dataclass(frozen=True, slots=True)
class CommittedAssertionResult:
    client_op_id: str
    durable_assertion_id: str
    semantic_role: str


@dataclass(frozen=True, slots=True)
class CommitVerification:
    exact_child_read_back: bool = True


@dataclass(frozen=True, slots=True)
class RecordChildProof:
    """Complete digests from a verified publication of the exact compiled command."""

    header_sha256: str
    command_sha256: str

    def __post_init__(self) -> None:
        if any(
            not isinstance(value, str) or not re.fullmatch("[0-9a-f]{64}", value)
            for value in (self.header_sha256, self.command_sha256)
        ):
            raise ValueError("invalid record child proof")


@dataclass(frozen=True, slots=True)
class VerifiedCommittedChange:
    prepared_change_id: str
    dungeonmind_publication_id: str
    expected_parent_revision_id: str
    child_revision_id: str
    child_graph_payload_sha256: str | None
    object_results: tuple[CommittedObjectResult, ...]
    assertion_results: tuple[CommittedAssertionResult, ...]
    verification: CommitVerification = field(default_factory=CommitVerification)
    record_child: RecordChildProof | None = None
