"""Dispatch the sealed prospective change and verify Core's exact record readback."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from dungeonmind.application.vnext.errors import (
    KnowledgePublicationIdempotencyConflictError,
    KnowledgePublicationOutcomeUnknownError,
    KnowledgeStaleParentRevisionError,
)
from dungeonmind.application.vnext.record_publication import RecordPublicationIntent
from dungeonmind.contracts.vnext.prospective import (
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
)
from worldkeeper.application.contracts import PreparedWorldChange, RecordChildProof
from worldkeeper.integrations.dungeonmind.vnext_prepare import (
    compile_prepared_change_to_dungeonmind,
)

if TYPE_CHECKING:
    from dungeonmind.infrastructure.postgres.database import PostgresDatabase
    from dungeonmind.infrastructure.postgres.record_add import RecordAddCommand
    from dungeonmind.infrastructure.postgres.record_source import RecordSourceCommand

_Contribution = ProspectiveKnowledgeContribution | ProspectiveKnowledgeContributionV2


@dataclass(frozen=True, slots=True)
class DungeonMindRecordCommitAuthority:
    database: PostgresDatabase
    source: RecordSourceCommand
    authorize: Callable[[Any, _Contribution], bool]

    def _command(self, prepared: PreparedWorldChange) -> RecordAddCommand:
        try:
            plan = compile_prepared_change_to_dungeonmind(prepared)
        except (TypeError, ValueError) as exc:
            raise PreparedChangeIntegrityFailure("prepared meaning failed integrity") from exc
        proof = plan.record_parent
        if proof is None:
            raise PreparedChangeIntegrityFailure("expected a reviewed record parent")
        # The optional driver is needed only by this concrete Core adapter.
        from dungeonmind.infrastructure.postgres.record_add import RecordAddCommand

        return RecordAddCommand(
            contribution=plan.prospective_contribution,
            dispositions=tuple(plan.dispositions),
            publication=plan.publication,
            publication_id=plan.publication_id,
            domain_contract=plan.domain_contract,
            semantic_profile=plan.semantic_profile,
            source=self.source,
            source_intent=RecordPublicationIntent(
                prepared.space_id,
                proof.source_publication_id,
                proof.source_command_sha256,
                proof.source_header_sha256,
            ),
            authorize=self.authorize,
            expected_parent_header_sha256=proof.header_sha256,
        )

    def commit_and_verify(self, prepared: PreparedWorldChange) -> CommitAuthorityWitness:
        command = self._command(prepared)
        try:
            intent = command.prepare(self.database)
        except (DungeonMindError, PermissionError, ValueError) as exc:
            raise CommitAuthorityIntegrityFailure("record plan unavailable") from exc
        if (intent.space_id, intent.publication_id) != (
            prepared.space_id,
            prepared.dungeonmind_publication_id,
        ):
            raise CommitAuthorityIntegrityFailure("record intent identity mismatch")

        uncertain = False
        try:
            command.dispatch(self.database, intent)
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
            result = command.read(self.database, intent)
            if (
                result is None
                or result.space_id != intent.space_id
                or result.publication_id != intent.publication_id
                or result.published_revision_id != child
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
