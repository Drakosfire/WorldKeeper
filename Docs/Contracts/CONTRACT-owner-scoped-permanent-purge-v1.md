# Owner-scoped permanent purge v1

WorldKeeper binds a confirmed action to one owner, one target and the exact
impact a person reviewed. DungeonMind determines durable eligibility and
performs deletion. Buddy owns the authenticated interaction, the exclusive World
binding and local cleanup. [OverMind #119](https://github.com/Drakosfire/DungeonOverMind/issues/119)
tracks integration. This contract alone enables no destructive action.

## Public API

```python
from worldkeeper import (
    NativePdfSourceRevisionPurgeTarget,
    OwnerScopedPurgeCoordinator,
    PurgePreviewRequest,
)

service = OwnerScopedPurgeCoordinator(authority)
target = NativePdfSourceRevisionPurgeTarget(bound_space_id, source_revision_id)
preview = service.preview_purge(PurgePreviewRequest(owner_subject, target))
```

| Public target | Identity in the bound native World |
| --- | --- |
| `GraphObjectPurgeTarget(space_id, durable_object_id)` | One published entity or assertion. The native request binds its kind. |
| `NativePdfSourceRevisionPurgeTarget(space_id, source_revision_id)` | One active public, unwithdrawn PDF revision. The native request also binds the content SHA-256. |
| `WorldPurgeTarget(space_id)` | The entire authorized native space. |

Unsupported targets fail before preview. Only an explicit World target requests
whole-World deletion. A PDF content digest verifies bytes. It must never select
rows for deletion. Other uploads with identical bytes must survive. Source
withdrawal cannot prove deletion.

## Review and confirmation

`OwnerScopedPurgeAuthority.preview_purge(request)` returns `PurgeAuthorityPreview`.
The authority resolves authorization independently. It supplies the owner,
target, exact authority version, affected and protected counts and a tuple of
blockers with distinct codes. Each blocker has a positive integer count. Any
blocker prevents both commit and recovery of that preview.

`PurgeCounts` has nine nonnegative integer dimensions. They are `objects`,
`assertions`, `evidence_refs`, `source_records`, `source_bytes`, `citations`,
`publications`, `revisions` and `receipts`. Dimensions may overlap. For example,
publication receipts are a subset of receipts. Show each dimension separately.
A refusal can have zero affected counts and still be unsafe.

For a PDF, check graph evidence across history, assertion and alias citations,
derived sources, dependent revisions, publications and shared storage. Missing
dependency inventory also blocks execution. Protected counts describe retained
records within the authorized scope. Never expose another owner's inventory.

The canonical v1 preview digest covers the schema, owner, typed target,
authority version, both count sets and ordered blockers. WorldKeeper derives
`purge_id` and `confirmation` deterministically. This binds the review to the
exact impact. Anyone holding the preview can derive those values. The host
must separately authenticate the actor, obtain explicit consent and persist
the original request, both previews and a durable operation fence.

Only after that review and fence may the host issue the command.

```python
result = service.commit_purge(
    stored_preview,
    confirmation=echoed_confirmation,
    confirmed_by=authenticated_owner_subject,
)
```

A mismatched confirmation raises `PurgeConfirmationMismatch`. The coordinator
submits the owner, target, purge ID, expected authority version, preview digest
and confirmer. The durable authority must recheck all inputs and dependencies
under lock. A stale uncommitted request requires a fresh review. Never
silently substitute a different revision, operation ID or preview.

## Recovery and proof

The durable port implements `commit_purge(command)` and
`recover_purge(owner_id, target, purge_id)`. The latter is read-only. Explicit
recovery and automatic recovery after `PurgeAuthorityUnavailable` use the same
owner, target and operation. WorldKeeper stores no recovery ledger.

```python
result = service.recover_purge(stored_preview, confirmation=echoed_confirmation)
```

Every result must match the original purge ID, owner, target and prior version.
It must supply a nonblank resulting version, identical protected counts and
the explicit keyword argument `shared_data_preserved=True`. Omitted proof,
false values and truthy substitutes cannot release local cleanup.

| Outcome | Required evidence and host action |
| --- | --- |
| `VerifiedPurgeResult` | Deleted counts exactly match the affected counts and every remaining count is zero. Recovery sets `recovered=True`. Resume idempotent local cleanup. |
| `PurgePartialFailure` | A nonempty remainder plus deleted counts equals the reviewed impact in every dimension. Keep the fence and retry only that same confirmed operation. |
| `PurgeOutcomeUnknown` | No matching durable answer is available. Retain the fence, reauthenticate and probe the same receipt. |
| `PurgeAuthorityIntegrityFailure` | A returned proof is inconsistent. Stop and investigate. |

The unified PostgreSQL authority commits deletion and its receipt atomically.
Buddy cleanup can still fail independently. Keep the local fence through cleanup
and invalidate stale caches, references and selections. Never infer durable
success from a missing item in the library.

## Integration and verification

The [guarded adapter in WorldKeeper #22](https://github.com/Drakosfire/WorldKeeper/pull/22)
and [DungeonMind #340](https://github.com/Drakosfire/DungeonMind/pull/340) supply
the production integration under review. Use only the unified authority and
its migration. Keep the feature disabled until compatible versions, migrated
readers, an exclusive owner guard, complete dependency inventories, explicit
consent, a durable write fence and cleanup recovery have been proven together.

Run `tests/test_owner_scoped_purge.py` and `tests/test_package_boundary.py`
against disposable fakes. Exercise the real adapter with Core's
`tests/integration/test_worldkeeper_confirmed_deletion.py` only against a fresh
disposable PostgreSQL database. No live or user World may serve as a fixture.
