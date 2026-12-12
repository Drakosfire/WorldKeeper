# HANDOFF — WK owner-scoped permanent purge boundary

**Status:** ACTIVE — operator-authorized implementation / review pending  
**Created:** 2026-12-12  
**Repository:** `Drakosfire/WorldKeeper`  
**Design/implementation base:** `main@1eeb28342f4bc81ced92bc108bcf3f5b4aadeb2a`  
**Branch:** `purge/owner-scoped-permanent-boundary`  
**PR topology:** parallel-independent from open process-only PR #15  
**Operator authorization:** confirmed permanent deletion from Buddy's World library; WorldKeeper graph-object + World purge boundary; disposable fixtures only; never delete user data  
**Coordination owner:** DungeonOverMind for cross-repository sequencing  
**Buddy thread:** `01a266c5-5021-7830-849b-011de1966225`

## Mission

Add one transport-neutral semantic boundary for permanent owner-scoped purge:

```text
owner + exact target
→ durable-authority preview
→ affected/protected counts + blockers + exact version
→ immutable confirmation
→ explicit confirmed purge
→ verified durable outcome
→ safe same-operation retry/recovery
```

Targets:

- one durable graph object;
- one whole World/KnowledgeSpace.

## Invariant

WorldKeeper coordinates exact reviewed deletion meaning but never becomes the
durable deletion authority.

A successful result must prove:

```text
exact owner
exact target
exact reviewed authority version
deleted == reviewed owner-owned affected counts
protected shared data unchanged
no remaining owner-owned work
```

A partial result is not success. It must prove:

```text
deleted + remaining == reviewed affected counts
protected shared data unchanged
same deterministic purge_id remains retry-safe
```

## API lease

Create/export:

```text
GraphObjectPurgeTarget
WorldPurgeTarget
PurgeCounts
PurgeBlocker
PurgePreviewRequest
PurgeAuthorityPreview
PurgePreview
PurgeCommand
PurgeAuthorityResult
VerifiedPurgeResult
OwnerScopedPurgeAuthority
WorldPurgeService
OwnerScopedPurgeCoordinator

PurgeAuthorityUnavailable
PurgeVersionConflict
PurgeAuthorityIntegrityFailure
PurgeConfirmationMismatch
PurgeBlocked
PurgePartialFailure
PurgeOutcomeUnknown
```

Canonical contract:
`Docs/Contracts/CONTRACT-owner-scoped-permanent-purge-v1.md`.

## Write lease

```text
src/worldkeeper/application/purge.py
src/worldkeeper/application/__init__.py
src/worldkeeper/__init__.py
tests/test_owner_scoped_purge.py
tests/test_package_boundary.py
Docs/Contracts/CONTRACT-owner-scoped-permanent-purge-v1.md
Docs/Plans/HANDOFF-WK-owner-scoped-permanent-purge.md
```

A small README pointer may be added if useful.

## Explicit exclusions

Do not add:

- HTTP or FastAPI;
- WorldKeeper persistence/migrations;
- a WorldKeeper purge recovery database;
- direct SQL/database deletion;
- a fake production DungeonMind adapter;
- Buddy UI or local/application-state deletion;
- source Adventure/session deletion;
- identity merge/reconciliation;
- automatic graph ownership inference in WorldKeeper;
- user or live World fixtures.

## Durable-authority prerequisite

Production integration requires DungeonMind to implement
`OwnerScopedPurgeAuthority` semantics:

- exact owner/target/version preview;
- owner-owned affected counts;
- protected shared counts;
- shared-reference blockers;
- physical durable deletion;
- idempotent `purge_id`;
- durable partial-progress/terminal recovery;
- proof that protected shared data survived.

If DungeonMind cannot provide those semantics without a new durable contract,
return the requirement to DungeonOverMind rather than adding persistence here.

## Verification

Use only disposable fake authorities.

Required proof:

- graph-object preview;
- whole-World preview/commit;
- exact confirmation/version binding;
- shared-reference blocker;
- protected shared data;
- exact affected-count verification;
- stale-version refusal;
- safe replay;
- partial result + same-preview completion;
- read-only recovery of partial state;
- lost-response terminal recovery;
- unknown-outcome classification;
- malformed authority witness refusal;
- no transport/persistence/DungeonMind import in purge module.

## Delivery

Implementation completes by opening one WorldKeeper PR. Merge remains separately
authorized.

Cross-owner blocker/contract must be reported to DungeonOverMind and delivery
status returned to the Buddy thread.
