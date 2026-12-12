# Contract — Owner-scoped permanent purge v1

**Status:** In review with a guarded adapter. Activation is pending.
**Owner:** WorldKeeper  
**Durable authority:** DungeonMind via the [guarded adapter](CONTRACT-dungeonmind-purge-adapter-v1.md)
**Product client:** DungeonBuddy owns UI, local/application-state deletion, and user confirmation presentation

## Purpose

Coordinate confirmed permanent deletion of durable World knowledge without making
WorldKeeper a second durable authority.

The supported targets are

- one published entity or assertion within a World
- one native PDF source revision within a World
- one whole World/KnowledgeSpace

WorldKeeper does not decide graph ownership, discover shared-data dependencies,
delete database rows, or maintain a purge recovery ledger. The injected durable
purge authority owns those responsibilities.

## Public API

```python
PurgePreviewRequest(
    owner_id: str,
    target: GraphObjectPurgeTarget | NativePdfSourceRevisionPurgeTarget | WorldPurgeTarget,
)

preview = WorldPurgeService.preview_purge(request)

result = WorldPurgeService.commit_purge(
    preview,
    confirmation=preview.confirmation,
    confirmed_by="user:...",
)

recovered = WorldPurgeService.recover_purge(
    preview,
    confirmation=preview.confirmation,
)
```

Concrete coordinator:

```python
OwnerScopedPurgeCoordinator(authority: OwnerScopedPurgeAuthority)
```

## Preview contract

The durable authority returns one exact owner-scoped witness:

```text
owner_id
target
authority_version
affected counts
protected-shared counts
blockers
```

Affected/protected counts cover:

```text
objects
assertions
evidence refs
source records
source bytes
citations
publications
revisions
receipts
```

WorldKeeper hashes that exact witness into:

```text
purge_id
confirmation
```

The confirmation therefore changes if owner, target, exact authority version,
affected counts, protected-shared counts, or blockers change.

## Shared-data protection

`affected` means records the durable authority says are owned by the requested
owner and eligible for removal.

`protected_shared` counts the scoped records the purge must preserve, including
unrelated records retained in the same World. Never expose another owner's inventory.

A nonzero protected-shared count does not itself block an otherwise safe purge.
The durable authority must return `shared_data_preserved=True` in the terminal
witness and the counts must match the preview.

Unsafe references are represented as blockers, for example:

```text
PurgeBlocker(
  code="shared_reference",
  count=2,
  detail="non-owned assertions still reference this object",
)
```

Any blocker prevents WorldKeeper from sending a commit command.

## Exact-version confirmation

The commit command contains:

```text
purge_id
owner_id
target
expected_authority_version
expected_preview_digest
confirmed_by
```

A changed durable authority version must fail closed with
`PurgeVersionConflict`; the caller must obtain a fresh preview.

WorldKeeper never silently re-previews or confirms changed meaning.

## Retry and recovery

The same exact preview always produces the same `purge_id`. Retrying the same
confirmed preview therefore addresses the same durable purge operation.

The durable authority owns idempotency and recovery:

```python
commit_purge(command) -> PurgeAuthorityResult
recover_purge(owner_id, target, purge_id) -> PurgeAuthorityResult | None
```

WorldKeeper owns no persistent purge ledger.

If commit loses its response via `PurgeAuthorityUnavailable`, WorldKeeper probes
`recover_purge`:

- completed result -> return `VerifiedPurgeResult(recovered=True)`;
- partial result -> raise retry-safe `PurgePartialFailure`;
- no durable result -> raise retry-safe `PurgeOutcomeUnknown`.

A partial result must partition the exact reviewed owner-owned impact:

```text
deleted + remaining == preview.affected
```

Retrying the same confirmed preview is the only authorized resume operation.

A completed result must report:

```text
deleted == preview.affected
remaining == zero
protected_shared == preview.protected_shared
shared_data_preserved == true
```

Any mismatch is `PurgeAuthorityIntegrityFailure`.

## Ownership boundary

### DungeonBuddy

Owns:

- destructive-action UI;
- display names and human-readable consequences;
- local/application-state deletion;
- current-session / pending-edit product guards;
- collecting explicit user confirmation;
- refreshing local inventories after a verified durable result.

Buddy must not infer durable graph purge success from local deletion.

### WorldKeeper

Owns:

- owner-scoped purge request shape;
- immutable preview binding;
- deterministic purge identity/confirmation;
- exact-version commit coordination;
- shared-protection/blocker propagation;
- retry/recovery coordination;
- result integrity verification.

### DungeonMind

Provides the durable operations behind the `OwnerScopedPurgeAuthority` adapter.
Responsibilities include

- validating the locked ownership and dependency evidence supplied by Buddy;
- affected/protected counts;
- shared-reference blockers;
- durable exact version;
- physical durable deletion;
- atomicity or durable partial-progress state;
- idempotency;
- recovery;
- final proof that protected shared data survived.

## Activation

The [DungeonMind adapter](CONTRACT-dungeonmind-purge-adapter-v1.md) requires
compatible dependencies, a migrated native authority and a trusted Buddy
guard. Keep the feature disabled until the owner check, dependency inventory,
durable local write fence and cleanup recovery are proven together.

## Verification boundary

Tests use only disposable in-memory fake authorities. They prove:

- graph-object, PDF revision and World previews;
- owner/version/count binding;
- shared-data blockers;
- protected-shared preservation;
- stale-version refusal;
- exact confirmation;
- safe replay;
- partial-progress recovery/retry;
- lost-response recovery;
- unknown-outcome classification;
- malformed authority witness refusal;
- no DungeonMind/transport/persistence imports in the WorldKeeper purge module.

No user or live World data is read or deleted by this slice.
