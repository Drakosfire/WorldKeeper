# DungeonMind adapter for confirmed permanent purge

This extends [the owner-scoped purge contract](CONTRACT-owner-scoped-permanent-purge-v1.md)
under [DungeonOverMind #119](https://github.com/Drakosfire/DungeonOverMind/issues/119).
It supplies the adapter that the original boundary left open. The host must compose
a compatible DungeonMind deletion authority and Buddy owner guard. Installing this
package alone does not activate any deletion path.

## Composition

Create a fresh adapter for each operation and authenticated request. Only Buddy's
trusted backend resolves the active, exclusive World binding and local inventory.

```python
from dungeonmind.infrastructure.postgres.vnext_deletion import PostgresDeletionAuthority
from worldkeeper import OwnerScopedPurgeCoordinator, PurgePreviewRequest
from worldkeeper.integrations.dungeonmind import DungeonMindPurgeAuthority

adapter = DungeonMindPurgeAuthority(
    authority=PostgresDeletionAuthority(database, guard=buddy_locked_scope),
    actor_subject=session_subject,
    request=native_request,
    native_preview=stored_native_preview,  # None for a fresh preview
    pin_receipt_sha256=buddy_journal.pin_receipt_sha256,
)
service = OwnerScopedPurgeCoordinator(adapter)
```

The exact native request contains a canonical UUID `operation_id`, `owner_subject`,
`managed_world_id`, `space_id`, positive integer `catalog_revision` and
`binding_version`, `inventory_sha256`, `expected_revision_id`, `target_kind`
and `target_id`. Include `content_sha256` only for a PDF. Hash fields use
lowercase hexadecimal SHA-256.

| Native kind | Target for PurgePreviewRequest | Exact native target_id |
| --- | --- | --- |
| world | WorldPurgeTarget(space_id) | Bound space_id |
| entity | GraphObjectPurgeTarget(space_id, entity_id) | Published entity ID |
| assertion | GraphObjectPurgeTarget(space_id, assertion_id) | Published assertion ID |
| pdf_revision | NativePdfSourceRevisionPurgeTarget(space_id, source_revision_id) | Exact source revision ID |

The native preview digest binds the full typed request, native state and counts.
It becomes the WorldKeeper authority version. Equal target strings across entity
and assertion namespaces remain distinct. A PDF content hash binds the bytes the
owner reviewed. It never selects rows to delete.

## Review and execution

1. Call `service.preview_purge(PurgePreviewRequest(session_subject, target))`.
   Show the returned affected and protected counts with Buddy's local impact.
   Blocked previews have no executable native preview. Show the blockers and
   dependency counts. Zero affected counts on a refusal do not establish safety.
2. Keep the exact request, eligible WorldKeeper preview and
   `adapter.native_preview` in the owner-scoped Buddy journal. Native counts
   distinguish aliases, affected rows, native sources, PDF revisions and PDF
   bytes. WorldKeeper combines native and PDF records into `source_records`.
   Its `source_bytes` measures PDF bytes. Publication receipts are a subset of
   all receipts. Counts overlap and must not be summed into a total.
3. Require explicit confirmation of that stored preview, then durably freeze
   Buddy writes for the affected scope. Bind the operation to the request's
   canonical SHA-256, the preview's `authority_version` and its `purge_id`.
   Recheck the authenticated owner, exclusive binding, local inventory and
   versions under the Buddy guard through the native commit. For an active PDF
   operation the guard must supply exact `dependent_citations`,
   `dependent_publications` and `shared_byte_references`. Missing or nonzero
   dependency counts block deletion.
4. Restore the adapter with the original trusted request and native preview.
   Call `service.commit_purge(stored_preview, echoed_confirmation, session_subject)`.
   A successful call verifies an independently read DungeonMind receipt. The
   adapter exposes a detached `native_receipt` for the host. For graph writes
   the new authority version is the verified child revision ID. A World has no
   remaining head and a PDF leaves the graph head unchanged. For both, the
   new authority version is the canonical receipt hash.
5. Complete Buddy-local deletion idempotently only after the verified result.
   Keep recovery authority scoped to this exact operation until cleanup finishes.

## Recovery

The adapter remembers the canonical SHA-256 of the first valid native response
before checking the independently stored receipt. Every later acknowledgement
and receipt on that instance must match, including the graph child revision.
Only an independent receipt read can populate `native_receipt`. A confirmation
response or journal digest alone never permits cleanup.

For recovery across restarts, supply the same trusted Buddy journal callback on
each adapter. Without it, the comparison lasts only for the adapter's lifetime.
The callback `pin_receipt_sha256(purge_id, digest)` runs synchronously on the
first validated confirmation response or, after a lost response, the first valid
receipt. Within the authenticated owner's existing fenced operation, atomically
store the digest if absent and return the original stored digest. Never overwrite
it or use a digest supplied by a client. A journal failure must stop cleanup and
leave the fence intact. WorldKeeper owns no durable state.

After an interrupted call, reauthenticate and rebuild the adapter from the
journal. Call `service.recover_purge(stored_preview, echoed_confirmation)`.
This only reads DungeonMind's receipt. DungeonMind commits atomically. Buddy's separate
cleanup can fail after that commit and must resume from this verified result.

A missing or unavailable receipt can yield `PurgeOutcomeUnknown`. Retain the
freeze. Read the original decision before considering cancellation. Never
resubmit deletion to resolve an unknown outcome.
A recovery-only guard cannot start a new native write. A guard denial stops the
attempt. Conflicting receipts or corrupt evidence raise
`PurgeAuthorityIntegrityFailure` and require investigation. A stale uncommitted
proposal requires a fresh review. Never substitute the latest graph head or a
fresh operation ID while an earlier outcome is unresolved.

## Unused World reservations

The proposed DungeonOverMind #159 reservation path requires DungeonMind #346.
Buddy must bind the exact owner and provisioning reservation under its guard.
Pass ReservedWorldPurgeTarget(space_id, absent_provisioning_id) and replace the
expected_revision_id field in the World request with absent_provisioning_id.
An unavailable head alone never establishes absence. DungeonMind verifies both
identity namespaces and permanently retires the reservation on confirmation.

Every affected and protected native count must be zero. Local content belongs
in Buddy's separate impact review. Require the original independently verified
receipt before local cleanup, even when no graph ever existed. An initialized
graph still requires a separately authorized revision. This adapter change
does not activate the path or grant access.

## Interrupted commands (proposed DungeonOverMind #158)

Requires Core #348 and migration 0029. Keep this path disabled until Buddy
can supply a separately authorized cancellation guard and durably settle
both outcomes. No permission comes from the browser.

Reauthenticate and reconstruct the adapter from the original owner, target,
request and native preview. Pass the journaled WorldKeeper preview and
confirmation to purge_decision. This is a read-only operation. None means
unresolved. Missing, conflicting or unavailable evidence never unfreezes a
World. If the decision is absent and the claim is still pending, the host
may call cancel_purge with the same inputs under the exclusive owner guard.
It validates the response and independently reads the decision. On lost
response use purge_decision again.

* VerifiedPurgeResult carries the original success. Verify native_receipt
  and its journal pin before finishing only outstanding cleanup.
* VerifiedPurgeCancellation represents dm_deletion_cancellation_v1. Under
  lock match operation_id, purge_id, request_sha256 and preview_sha256 to
  the pending claim and reject any success pin or cleanup. Atomically
  record the cancellation and release only this freeze. Preserve content.
  Require new review, consent and IDs for another deletion.
