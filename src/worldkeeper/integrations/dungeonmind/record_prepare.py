"""Read Core's named record dependencies without loading a graph or owning a session."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from hashlib import sha256
from typing import TYPE_CHECKING, Protocol

from dungeonmind.application.vnext.converted_passage import (
    ConvertedExtensionIntent,
    ConvertedPassageIntent,
)
from dungeonmind.application.vnext.record_add import AddLookup
from dungeonmind.application.vnext.record_document import DocumentPassageIntent, PdfPassageIntent
from dungeonmind.application.vnext.record_publication import RecordPublicationIntent
from dungeonmind.application.vnext.record_revision import RecordRevision
from dungeonmind.contracts.vnext.knowledge import KnowledgeRevision
from dungeonmind.domain.canonical import canonical_sha256
from dungeonmind.domain.errors import DungeonMindError, PersistenceUnavailableError

from worldkeeper.application.authority import (
    AuthorityIntegrityFailure,
    AuthorityUnavailable,
    PreparationAuthorityRef,
    PreparationAuthorityWitness,
    PreparationEvidenceWitness,
)
from worldkeeper.application.contracts import (
    ConvertedExtensionProof,
    ConvertedPassageProof,
    DocumentPassageProof,
    PdfPassageProof,
    RecordParentProof,
)

if TYPE_CHECKING:
    from dungeonmind.infrastructure.postgres.record_add import RecordPreparation


class RecordReader(Protocol):
    """The host binds Core's database, source command and access policy."""

    def __call__(
        self,
        *,
        space_id: str,
        expected_parent_revision_id: str,
        entity_ids: frozenset[str],
        evidence_ref_ids: frozenset[str],
        source_intent: RecordPublicationIntent
        | ConvertedPassageIntent
        | DocumentPassageIntent
        | PdfPassageIntent,
    ) -> RecordPreparation: ...


@dataclass(frozen=True, slots=True)
class DungeonMindRecordPreparationAuthority:
    reader: RecordReader
    expected_parent_revision_id: str
    source_intent: (
        RecordPublicationIntent | ConvertedPassageIntent | DocumentPassageIntent | PdfPassageIntent
    )

    def read_change_dependencies(
        self, space_id: str, *, entity_ids: frozenset[str], evidence_ref_ids: frozenset[str]
    ) -> PreparationAuthorityWitness:
        if space_id != self.source_intent.space_id:
            raise AuthorityIntegrityFailure("source belongs to another space")
        try:
            selected = self.reader(
                space_id=space_id,
                expected_parent_revision_id=self.expected_parent_revision_id,
                entity_ids=entity_ids,
                evidence_ref_ids=evidence_ref_ids,
                source_intent=self.source_intent,
            )
        except PersistenceUnavailableError as exc:
            raise AuthorityUnavailable("record preparation unavailable") from exc
        except (PermissionError, DungeonMindError, ValueError) as exc:
            raise AuthorityIntegrityFailure("record preparation refused") from exc

        parent = selected.parent
        matches = selected.dependencies
        lookup = AddLookup(
            space_id, self.expected_parent_revision_id, entity_ids, frozenset(), evidence_ref_ids
        )
        evidence = sorted(matches.evidence, key=lambda item: item.evidence_ref_id)
        ids = {item.evidence_ref_id for item in evidence}
        if (
            not isinstance(parent, (RecordRevision, KnowledgeRevision))
            or parent.space_id != space_id
            or parent.revision_id != self.expected_parent_revision_id
            or selected.source_intent != self.source_intent
            or matches.lookup != lookup
            or matches.assertion_ids
            or not matches.entity_ids <= entity_ids
            or not ids <= evidence_ref_ids
            or len(ids) != len(evidence)
        ):
            raise AuthorityIntegrityFailure("record preparation context mismatch")
        intent = self.source_intent
        proof: ConvertedPassageProof | RecordParentProof | DocumentPassageProof | PdfPassageProof
        if isinstance(intent, (DocumentPassageIntent, PdfPassageIntent)):
            hashes = {
                e.evidence_ref_id: canonical_sha256(e.model_dump(mode="json")) for e in evidence
            }
            if (
                intent.space_id != space_id
                or intent.parent_revision_id != parent.revision_id
                or intent.parent_envelope_sha256 != canonical_sha256(parent.model_dump(mode="json"))
                or not ids
                or ids != evidence_ref_ids
                or intent.evidence_sha256 != canonical_sha256(hashes)
                or any(
                    e.evidence_role != "support"
                    or not e.can_open_source
                    or not e.can_highlight_span
                    for e in evidence
                )
            ):
                raise AuthorityIntegrityFailure("document selection mismatch")
            try:
                if isinstance(intent, PdfPassageIntent):
                    regions = [e for e in evidence if not e.source_span_ref_id]
                    if not regions or any(
                        not e.source_locator
                        or not e.source_revision_id
                        or e.evidence_ref_id
                        != "pdf-region:" + sha256(e.source_locator.encode()).hexdigest()
                        for e in regions
                    ):
                        raise ValueError("missing or changed PDF region")
                    proof = PdfPassageProof(**asdict(intent))
                else:
                    documents = {(e.source_artifact_id, e.source_revision_id) for e in evidence}
                    if len(documents) != len({artifact for artifact, _ in documents}) or not all(
                        e.source_artifact_id and e.source_revision_id and e.source_span_ref_id
                        for e in evidence
                    ):
                        raise ValueError("expected one revision per text document")
                    proof = DocumentPassageProof(**asdict(intent))
            except ValueError as exc:
                raise AuthorityIntegrityFailure("invalid document proof") from exc
        elif isinstance(intent, ConvertedPassageIntent):
            if (
                intent.parent_revision_id != parent.revision_id
                or intent.parent_envelope_sha256 != canonical_sha256(parent.model_dump(mode="json"))
                or ids != {intent.evidence_ref_id}
                or ids != evidence_ref_ids
                or not evidence[0].can_open_source
                or not evidence[0].can_highlight_span
                or intent.evidence_sha256 != canonical_sha256(evidence[0].model_dump(mode="json"))
            ):
                raise AuthorityIntegrityFailure("converted passage selection mismatch")
            try:
                if isinstance(intent, ConvertedExtensionIntent):
                    proof = ConvertedExtensionProof(**asdict(intent))
                else:
                    proof = ConvertedPassageProof(**asdict(intent))
            except ValueError as exc:
                raise AuthorityIntegrityFailure("converted passage proof invalid") from exc
        else:
            if not isinstance(parent, RecordRevision):
                raise AuthorityIntegrityFailure("record parent required")
            proof = RecordParentProof(
                header_sha256=parent.header_sha256,
                source_publication_id=intent.publication_id,
                source_command_sha256=intent.command_sha256,
                source_header_sha256=intent.header_sha256,
            )
        domain, profile = parent.domain_contract_ref, parent.semantic_profile_ref
        return PreparationAuthorityWitness(
            space_id=space_id,
            head_revision_id=parent.revision_id,
            graph_payload_sha256=None,
            domain_contract_ref=PreparationAuthorityRef(
                domain.domain_id, domain.domain_revision, domain.descriptor_sha256
            ),
            semantic_profile_ref=PreparationAuthorityRef(
                profile.profile_id, profile.profile_revision, profile.descriptor_sha256
            ),
            durable_entity_ids=tuple(sorted(matches.entity_ids)),
            evidence_witnesses=tuple(
                PreparationEvidenceWitness(
                    evidence_ref_id=item.evidence_ref_id,
                    source_artifact_id=item.source_artifact_id,
                    source_revision_id=item.source_revision_id,
                    evidence_role=item.evidence_role,
                    locator=item.locator,
                    uri=item.uri,
                    source_locator=item.source_locator,
                    line_ref=item.line_ref,
                    source_span_ref_id=item.source_span_ref_id,
                )
                for item in evidence
            ),
            record_parent=proof,
        )
