# WorldKeeper handoff for permanent deletion

The authorized World library change is in review on
[`purge/owner-scoped-permanent-boundary`](https://github.com/Drakosfire/WorldKeeper/pull/21).
The implementation base is `main@1eeb28342f4bc81ced92bc108bcf3f5b4aadeb2a`.
The operator authorized disposable fixtures only. Merge, deployment and live
data operations require separate authorization.

## Boundary

The [owner-scoped purge contract](../Contracts/CONTRACT-owner-scoped-permanent-purge-v1.md)
defines one review, confirmation and recovery API for a published entity,
a published assertion, one native PDF revision or a whole World.

WorldKeeper verifies the exact reviewed owner, target, authority version, impact
and protected counts at this boundary. The authority must explicitly attest to
shared-data preservation. Missing or inconsistent proof cannot release cleanup.
Both recovery paths pass the owner, typed target and deterministic purge ID.
Keep the digest stable across retries and process restarts.

## Delivery sequence

1. Review the coordinator and exports in #21. The base package remains
   transport-neutral and owns no persistence, UI or deletion SQL.
2. Review [DungeonMind #340](https://github.com/Drakosfire/DungeonMind/pull/340)
   as the only durable authority. It owns locked revalidation, physical deletion,
   identity fences and the atomic receipt. Hold the superseded PDF-only
   proposal #339. Never apply both 0026 migrations.
3. Recheck [WorldKeeper #22](https://github.com/Drakosfire/WorldKeeper/pull/22)
   against the accepted coordinator and Core revisions. Keep a single adapter,
   `DungeonMindPurgeAuthority`. Verify the joined tests against disposable
   PostgreSQL with pgvector. Confirm the adapter imports from the intended ref.
4. Buddy must authenticate the owner and lock the exclusive World binding and
   application inventory. Preserve the exact request and both previews. After
   explicit confirmation, persist the write fence before invoking the authority.
   Resume idempotent local cleanup only after verifying the same receipt. Hold
   the fence through uncertainty. Verify failure recovery and cache invalidation
   on disposable fixtures before enabling any product route.

## Verification and coordination

The coordinator tests cover exact target binding, count changes, blocked
references, shared-data protection, replay, partial results, lost responses
and read-only recovery. The package tests guard the transport and persistence
boundary. The adapter and PostgreSQL evidence belong to their respective PRs.
No Buddy UI, local session or Adventure deletion belongs in this change.

Report exact heads and remaining gates in
[DungeonOverMind #119](https://github.com/Drakosfire/DungeonOverMind/issues/119)
for Buddy delivery thread `01a266c5-5021-7830-849b-011de1966225`.

## Write scope

- `src/worldkeeper/application/purge.py`
- `src/worldkeeper/application/__init__.py`
- `src/worldkeeper/__init__.py`
- `tests/test_owner_scoped_purge.py`
- `tests/test_package_boundary.py`
- `Docs/Contracts/CONTRACT-owner-scoped-permanent-purge-v1.md`
- `Docs/Plans/HANDOFF-WK-owner-scoped-permanent-purge.md`
