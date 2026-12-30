"""Dispatch the sealed prospective change and verify Core's exact record readback."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING, Any

from dungeonmind.application.vnext.converted_passage import (
    ConvertedExtensionIntent,
    ConvertedPassageIntent,
)
from dungeonmind.application.vnext.errors import (
    KnowledgePublicationIdempotencyConflictError,
    KnowledgePublicationOutcomeUnknownError,
    KnowledgeStaleParentRevisionError,
)
from dungeonmind.application.vnext.record_add import RecordLinkAdmissionDenied
from dungeonmind.application.vnext.record_document import DocumentPassageIntent, PdfPassageIntent
from dungeonmind.application.vnext.record_publication import RecordPublicationIntent
from dungeonmind.contracts.vnext.native_source import (
    NativeSourceAdmissionReceiptV1,
    NativeSourceAdmissionReceiptV2,
)
from dungeonmind.contracts.vnext.prospective import (
    KnowledgeProspectivePublicationResult,
    ProspectiveKnowledgeContribution,
    ProspectiveKnowledgeContributionV2,
)
from dungeonmind.domain.errors import DungeonMindError, PersistenceUnavailableError

from worldkeeper.application.authority import CommitAuthorityWitness, CommitResultBinding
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
from worldkeeper.application.contracts import (
    ConvertedExtensionProof,
    ConvertedPassageProof,
    DocumentPassageProof,
    PdfPassageProof,
    PreparedWorldChange,
    RecordChildProof,
    VerifiedCommittedChange,
)
from worldkeeper.integrations.dungeonmind.vnext_prepare import (
    compile_prepared_change_to_dungeonmind,
)

if TYPE_CHECKING:
    from dungeonmind.infrastructure.postgres.database import PostgresDatabase
    from dungeonmind.infrastructure.postgres.record_add import RecordAddCommand
    from dungeonmind.infrastructure.postgres.record_admission import RecordAdmissionUse
    from dungeonmind.infrastructure.postgres.record_document import RecordDocumentUse
    from dungeonmind.infrastructure.postgres.record_extension_passage import RecordExtensionUse
    from dungeonmind.infrastructure.postgres.record_neighborhood import (
        RecordConnectedAdmission,
        RecordLinkAdmission,
        RecordTargetAdmission,
    )
    from dungeonmind.infrastructure.postgres.record_pdf_support import RecordPdfUse
    from dungeonmind.infrastructure.postgres.record_source import RecordSourceCommand

_Contribution = ProspectiveKnowledgeContribution | ProspectiveKnowledgeContributionV2
_Readback = Callable[[], KnowledgeProspectivePublicationResult | None]


def _verify_documents(
    source: RecordDocumentUse, proof: DocumentPassageProof, prepared: PreparedWorldChange
) -> None:
    """Confirm each selected evidence key against its reviewed source revision."""
    primary = source.selection
    remaining = source.evidence_ref_ids
    if primary.admission_id != proof.admission_id:
        raise PreparedChangeIntegrityFailure("changed primary admission")
    for _, keys in source.companions:
        if not keys or not keys < remaining:
            raise PreparedChangeIntegrityFailure("ambiguous document partition")
        remaining = remaining - keys
    expected = {}
    admissions = set()
    artifacts = set()
    for document, keys in ((primary, remaining), *source.companions):
        if (
            document.space_id != proof.space_id
            or document.revision_id != proof.parent_revision_id
            or type(document.source_epoch) is not int
            or document.source_epoch != proof.source_epoch
            or document.admission_id in admissions
            or document.source_artifact_id in artifacts
        ):
            raise PreparedChangeIntegrityFailure("document differs from review")
        admissions.add(document.admission_id)
        artifacts.add(document.source_artifact_id)
        for key in keys:
            expected[key] = (document.source_artifact_id, document.source_revision_id)
    witnesses = prepared.evidence_witnesses
    if (
        len(witnesses) != len(expected)
        or expected.keys() != {e.evidence_ref_id for e in witnesses}
        or any(
            expected.get(e.evidence_ref_id) != (e.source_artifact_id, e.source_revision_id)
            or not e.source_span_ref_id
            or e.evidence_role != "support"
            for e in witnesses
        )
    ):
        raise PreparedChangeIntegrityFailure("document differs from reviewed evidence")


class RecordLinkRefused(RuntimeError):
    """Core checked the locked parent and declined a new connection."""


class RecordLookupUnavailable(RuntimeError):
    """The read failed temporarily. No publication outcome is implied."""


@dataclass(frozen=True, slots=True)
class WithdrawnChange:
    """Internal history for journal reconciliation, without current visibility."""

    committed: VerifiedCommittedChange
    withdrawal_epoch: int


@dataclass(frozen=True, slots=True)
class DungeonMindRecordCommitAuthority:
    database: PostgresDatabase
    source: (
        RecordSourceCommand
        | RecordAdmissionUse
        | RecordExtensionUse
        | RecordDocumentUse
        | RecordPdfUse
    )
    authorize: Callable[[Any, _Contribution], bool]
    link_admission: (
        RecordLinkAdmission | RecordConnectedAdmission | RecordTargetAdmission | None
    ) = None
    checkpoint_before_dispatch: Callable[[], None] | None = None
    expected_review: PreparedWorldChange | None = None

    def _command(self, prepared: PreparedWorldChange) -> RecordAddCommand:
        if self.expected_review is not None and prepared != self.expected_review:
            raise PreparedChangeIntegrityFailure(
                "record writer received a different prepared review"
            )
        try:
            plan = compile_prepared_change_to_dungeonmind(prepared)
        except (TypeError, ValueError) as exc:
            raise PreparedChangeIntegrityFailure("prepared meaning failed integrity") from exc
        proof = plan.record_parent
        if proof is None:
            raise PreparedChangeIntegrityFailure("expected a reviewed record parent")
        # The optional driver is needed only by this concrete Core adapter.
        from dungeonmind.infrastructure.postgres.record_add import RecordAddCommand
        from dungeonmind.infrastructure.postgres.record_admission import RecordAdmissionUse
        from dungeonmind.infrastructure.postgres.record_document import RecordDocumentUse
        from dungeonmind.infrastructure.postgres.record_extension_passage import RecordExtensionUse
        from dungeonmind.infrastructure.postgres.record_pdf_support import RecordPdfUse

        intent: (
            ConvertedPassageIntent
            | RecordPublicationIntent
            | DocumentPassageIntent
            | PdfPassageIntent
        )
        if isinstance(proof, PdfPassageProof) or isinstance(self.source, RecordPdfUse):
            if not isinstance(proof, PdfPassageProof) or not isinstance(self.source, RecordPdfUse):
                raise PreparedChangeIntegrityFailure("expected the reviewed PDF support")
            selection = self.source.selection
            witnesses = prepared.evidence_witnesses
            regions = [e.source_locator for e in witnesses if not e.source_span_ref_id]
            passages = {
                (e.evidence_ref_id, e.source_artifact_id, e.source_revision_id)
                for e in witnesses
                if e.source_span_ref_id
            }
            if (
                selection.space_id != proof.space_id
                or selection.revision_id != proof.parent_revision_id
                or type(selection.source_epoch) is not int
                or selection.source_epoch != proof.source_epoch
                or not regions
                or len(regions) != len(selection.locators)
                or set(regions) != set(selection.locators)
                or len(passages) != len(selection.passages)
                or passages
                != {
                    (p.evidence_ref_id, p.source_artifact_id, p.source_revision_id)
                    for p in selection.passages
                }
                or any(e.evidence_role != "support" for e in witnesses)
            ):
                raise PreparedChangeIntegrityFailure("PDF support differs from reviewed evidence")
            intent = PdfPassageIntent(**asdict(proof))
            header = None
        elif isinstance(proof, DocumentPassageProof) or isinstance(self.source, RecordDocumentUse):
            if not isinstance(proof, DocumentPassageProof) or not isinstance(
                self.source, RecordDocumentUse
            ):
                raise PreparedChangeIntegrityFailure("expected the reviewed document selection")
            _verify_documents(self.source, proof, prepared)
            intent = DocumentPassageIntent(**asdict(proof))
            header = None
        elif isinstance(proof, ConvertedPassageProof):
            if (
                not isinstance(self.source, RecordAdmissionUse)
                or type(self.source.selection.source_epoch) is not int
                or self.source.selection.source_epoch != proof.source_epoch
            ):
                raise PreparedChangeIntegrityFailure(
                    "converted passage requires original selection"
                )
            if isinstance(proof, ConvertedExtensionProof):
                intent = ConvertedExtensionIntent(**asdict(proof))
            else:
                intent = ConvertedPassageIntent(**asdict(proof))
            header = None
        else:
            intent = RecordPublicationIntent(
                prepared.space_id,
                proof.source_publication_id,
                proof.source_command_sha256,
                proof.source_header_sha256,
            )
            header = proof.header_sha256

        if isinstance(self.source, (RecordAdmissionUse, RecordExtensionUse)):
            if isinstance(intent, (DocumentPassageIntent, PdfPassageIntent)):
                raise PreparedChangeIntegrityFailure("expected a single passage")
            pin = self.source.selection
            if isinstance(self.source, RecordExtensionUse):
                # The extension published this evidence. Its own command seals
                # the original admission, even when that admission predates conversion.
                lookup = self.source.selection
                matches = (
                    lookup.extension_id == intent.publication_id
                    and type(lookup.source_epoch) is int
                    and lookup.source_epoch > 0
                )
            else:
                extension_id = (
                    proof.extension_id if isinstance(proof, ConvertedExtensionProof) else None
                )
                matches = (
                    self.source.selection.admission_id == intent.publication_id
                    and getattr(pin, "extension_id", None) == extension_id
                )
            if (
                pin.space_id != prepared.space_id
                or pin.revision_id != prepared.expected_parent_revision_id
                or not matches
                or len(prepared.evidence_witnesses) != 1
            ):
                raise PreparedChangeIntegrityFailure("passage differs from reviewed source")
            (witness,) = prepared.evidence_witnesses
            if (
                (isinstance(self.source, RecordExtensionUse) and not witness.source_span_ref_id)
                or pin.evidence_ref_id != witness.evidence_ref_id
                or pin.source_artifact_id != witness.source_artifact_id
                or pin.source_revision_id != witness.source_revision_id
            ):
                raise PreparedChangeIntegrityFailure("passage differs from reviewed evidence")

        authorize = self.authorize
        if self.expected_review is not None:
            # The host checks current access. Bind that check to the exact
            # contribution already compiled and verified by this adapter.
            expected = plan.prospective_contribution.model_dump_json()

            def authorize_review(conn: object, contribution: _Contribution) -> bool:
                matches_review = contribution.model_dump_json() == expected
                return self.authorize(conn, contribution) is True and matches_review

            authorize = authorize_review

        return RecordAddCommand(
            contribution=plan.prospective_contribution,
            dispositions=tuple(plan.dispositions),
            publication=plan.publication,
            publication_id=plan.publication_id,
            domain_contract=plan.domain_contract,
            semantic_profile=plan.semantic_profile,
            source=self.source,
            source_intent=intent,
            authorize=authorize,
            expected_parent_header_sha256=header,
            link_admission=self.link_admission,
        )

    def _plan(
        self, prepared: PreparedWorldChange
    ) -> tuple[RecordAddCommand, RecordPublicationIntent, _Readback]:
        command = self._command(prepared)
        intent, readback = command.prepare_with_readback(self.database)
        if (intent.space_id, intent.publication_id) != (
            prepared.space_id,
            prepared.dungeonmind_publication_id,
        ):
            raise CommitAuthorityIntegrityFailure("record intent identity mismatch")
        return command, intent, readback

    def _read_witness(
        self,
        prepared: PreparedWorldChange,
        intent: RecordPublicationIntent,
        readback: _Readback,
    ) -> CommitAuthorityWitness | None:
        result = readback()
        if result is None:
            return None
        return self._witness(prepared, intent, result)

    @staticmethod
    def _witness(
        prepared: PreparedWorldChange,
        intent: RecordPublicationIntent,
        result: KnowledgeProspectivePublicationResult,
    ) -> CommitAuthorityWitness:
        if (
            result.space_id != intent.space_id
            or result.publication_id != intent.publication_id
            or result.published_revision_id != intent.expected_published_revision_id
            or result.prospective_request_sha256 != intent.command_sha256
            or result.status != "published"
        ):
            raise ValueError("record readback differs from reviewed command")
        return CommitAuthorityWitness(
            space_id=result.space_id,
            publication_id=result.publication_id,
            expected_parent_revision_id=prepared.expected_parent_revision_id,
            child_revision_id=result.published_revision_id,
            child_graph_payload_sha256=None,
            results=tuple(
                CommitResultBinding(r.client_op_id, r.result_kind, r.durable_id)
                for r in result.results
            ),
            record_child=RecordChildProof(intent.header_sha256, intent.command_sha256),
        )

    def read_prepared_change(self, prepared: PreparedWorldChange) -> VerifiedCommittedChange | None:
        """Check the exact operation without dispatch. Absence can race an in-flight commit."""
        try:
            _, intent, readback = self._plan(prepared)
            witness = self._read_witness(prepared, intent, readback)
        except KnowledgePublicationIdempotencyConflictError as exc:
            raise PreparedChangeConflict(str(exc)) from exc
        except PersistenceUnavailableError as exc:
            raise RecordLookupUnavailable("record lookup unavailable") from exc
        except (DungeonMindError, PermissionError, ValueError) as exc:
            raise CommitAuthorityIntegrityFailure("record lookup refused") from exc
        if witness is None:
            return None
        return WorldChangeCommitter.verified_change_from_witness(prepared, witness)

    def read_withdrawn_change(
        self,
        prepared: PreparedWorldChange,
        *,
        source_receipt: NativeSourceAdmissionReceiptV1 | NativeSourceAdmissionReceiptV2,
    ) -> WithdrawnChange | None:
        """Verify a historical outcome without preparing a new publication or dispatching."""
        try:
            command = self._command(prepared)
            past = command.read_withdrawn_commit(self.database, source_receipt=source_receipt)
            if past is None:
                return None
            if (
                type(past.withdrawal_epoch) is not int
                or past.withdrawal_epoch <= source_receipt.source_authority_epoch
            ):
                raise ValueError("invalid withdrawal epoch")
            witness = self._witness(prepared, past.publication, past.result)
        except KnowledgePublicationIdempotencyConflictError as exc:
            raise PreparedChangeConflict(str(exc)) from exc
        except PersistenceUnavailableError as exc:
            raise RecordLookupUnavailable("record history unavailable") from exc
        except (DungeonMindError, PermissionError, ValueError) as exc:
            raise CommitAuthorityIntegrityFailure("record history refused") from exc
        return WithdrawnChange(
            WorldChangeCommitter.verified_change_from_witness(prepared, witness),
            past.withdrawal_epoch,
        )

    def commit_and_verify(self, prepared: PreparedWorldChange) -> CommitAuthorityWitness:
        try:
            command, intent, readback = self._plan(prepared)
        except (DungeonMindError, PermissionError, ValueError) as exc:
            raise CommitAuthorityIntegrityFailure("record plan unavailable") from exc
        if self.checkpoint_before_dispatch is not None:
            self.checkpoint_before_dispatch()
        uncertain = False
        try:
            command.dispatch(self.database, intent)
        except RecordLinkAdmissionDenied as exc:
            raise RecordLinkRefused("connection no longer available") from exc
        except KnowledgeStaleParentRevisionError as exc:
            raise PreparedChangeStale(str(exc)) from exc
        except KnowledgePublicationIdempotencyConflictError as exc:
            raise PreparedChangeConflict(str(exc)) from exc
        except (PersistenceUnavailableError, KnowledgePublicationOutcomeUnknownError):
            # Resolve a lost reply on a fresh connection before considering retry.
            uncertain = True
        except (DungeonMindError, PermissionError, ValueError) as exc:
            raise CommitAuthorityIntegrityFailure("record publication refused") from exc

        child = intent.expected_published_revision_id
        try:
            witness = self._read_witness(prepared, intent, readback)
            if witness is None:
                raise ValueError("record readback missing")
            return witness
        except Exception as exc:
            if uncertain:
                raise CommittedChangeOutcomeUnknown(
                    prepared_change_id=prepared.prepared_change_id,
                    publication_id=intent.publication_id,
                    expected_published_revision_id=child,
                ) from exc
            failure = (
                CommittedChangeVerificationUnavailable
                if isinstance(exc, PersistenceUnavailableError)
                else CommittedChangeVerificationIntegrityFailure
            )
            raise failure(
                prepared_change_id=prepared.prepared_change_id,
                publication_id=intent.publication_id,
                child_revision_id=child,
            ) from exc
