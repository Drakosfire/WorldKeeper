# Contract — PreparedWorldChange v0

**Status:** CURRENT APPLICATION CONTRACT, WK-4 commit active
**Owner:** WorldKeeper boundary
**Decision:** [ownership simplification](DECISION-worldkeeper-ownership-simplification.md)

## Meaning

`PreparedWorldChange` is one exact immutable interpretation of one intent
against one exact governed parent and authority context. One
`prepared_change_id` identifies that meaning. Re-preparation creates a new ID;
it does not mutate or reinterpret the old record.

```text
PreparedWorldChange
  prepared_change_id
  dungeonmind_publication_identity = derive(prepared_change_id)
  world / scope / profile context
  expected_parent_revision_id
  source and evidence context
  interpreted operations
  prospective result handles
  warnings / semantic failures
```

## Preparation dependencies

For a reader implementing `read_change_dependencies`, request the durable
subjects and endpoints, plus the evidence IDs on facts and relationships,
from one authenticated parent. Local result handles stay within the intent.
An empty selection requests no records. Refuse missing dependencies and
reject duplicate or unrequested results. A failed request cannot retry
through a broader read. Existing readers that only implement
`read_current_space` keep that interface. The snapshot adapter selects
from a single call to the host's `read_current_space`. This preserves any
host restrictions and preview evidence before filtering to the IDs named
in the change.

The native snapshot adapter still verifies the complete parent before
selecting the witnesses. Both paths preserve the snapshot digest, descriptor
pins and exact compilation.

### Record parents

An authorized record reader can supply a `RecordParentProof` instead of a
snapshot digest. Keep the exact space and expected parent ID. Seal the
full v2 header digest, the source publication ID and its command and
header digests, plus the selected evidence witnesses. The source can
precede the current parent when a subsequent edit uses that evidence.
Use the `record_parent_v2` key in the compiled plan and leave the
snapshot digest absent. Reject a missing or mixed proof. Legacy plan
digests stay unchanged.

Only a record-aware committer may dispatch that plan. It must recheck
the pinned source and parent through DungeonMind and independently verify
the exact child, publication and result bindings before returning success.
The snapshot committer refuses record plans before repository access.

## Prospective references

Each create operation has one `client_op_id` and one exact prospective result
inside this prepared transaction. A dependent relationship must visibly refer
to `result_of(client_op_id)` and is resolved to that same prospective result
before confirmation. The handle is neither a durable object ID nor permission
to publish an object first and repair its dependents later.

DungeonMind, not WorldKeeper, allocates the durable identity during one atomic
publication and returns the mapping. A changed proposal, stale parent,
changed authority, or changed evidence fails closed and requires re-prepare.

## Lifecycle ownership

WorldKeeper may retain only local prepared lifecycle (`active`, `expired`,
`invalidated`). DungeonMind owns durable publication outcomes and idempotent
replay (`not_published`, `committed`, `outcome_unknown`). WorldKeeper does not
mandate a second durable recovery ledger or a separate recovery protocol.

Confirmation preserves the exact prepared meaning. A successful result must be
verified against the exact immutable child revision reported by DungeonMind,
including returned durable object and relationship mappings.

Every `prepared_change_id` deterministically derives exactly one stable
`dungeonmind_publication_identity` (or is itself that identity). DungeonMind
durably records and replays publication outcome under it. Commit retries and
lost-response resolution reconstruct the same identity from the caller-held
prepared ID alone, not from retained WorldKeeper prepared state. A new prepared
ID receives a new publication identity without requiring a second Keeper ledger.

The minimum verified receipt returns the prepared ID, DungeonMind publication
identity, exact child revision, each `create_object client_op_id ->
durable_object_id`, each fact/relationship `client_op_id ->
durable_assertion_id` with semantic role, and proof of exact-child read-back.
Known durable success is preserved when exact-child verification is temporarily
unavailable or fails integrity; it is not relabeled outcome-unknown.

## Non-goals and gate

This contract does not require `recover_change`, `read_exact_change_result`,
`confirmation_binding`, `preparation_generation`, generic reconciliation,
automatic dedupe, generic attributes, or ordinary World read APIs. Those are
deferred unless a later authority decision establishes a concrete need.
`get_change_result(prepared_change_id)` is optional until a demonstrated caller
needs status inspection independently of a commit retry.

DungeonMind V5.4 at merged authority `6edb9e40…` proves prospective allocation,
substitution, atomicity, idempotency, and lost-response resolution. WK-3 may
produce an immutable compile-ready prospective plan. WK-4 may publish exactly
that caller-held prepared value and independently verify its exact child.

## Facts on selected existing objects
The bounded existing-object facts handoff extends UseExisting with nested
CreateFact literal/term assertions. Preparation copies and seals their exact
subject, values, metadata and evidence. They produce assertion result bindings
only, never prospective entity handles or a replacement-object result. The
existing Core publication, exact-child verification and retry path applies
unchanged. This does not establish source-qualified identity uniqueness or
authorize source admission or product cutover.

## Native record preparation

Bind Core's `read_record_preparation` to the database, admitted source
command and trusted access check. Supply that reader, the exact expected
parent and the original source intent to `DungeonMindRecordPreparationAuthority`.
It accepts one scoped read with matching IDs and returns a record proof.
A failed read cannot fall back to a broader graph. The host retains access
policy and session ownership. Preparation does not dispatch a write.

An edit citing one earlier v2 text passage can instead supply Core's
`RecordAdmissionUse` for both preparation and confirmation. Bind the
selection to the reviewed parent revision. Its source publication can
precede that parent. WorldKeeper requires the same World, parent,
admission, evidence ID, artifact and source revision as the sealed plan.
Core checks the original request and source intent under the writer locks.
The host must authorize the exact contribution, endpoints and passage.

## Native record confirmation

Use `DungeonMindRecordCommitAuthority` with the original authorized source
command, database and creation policy. The adapter recompiles the sealed
plan, passes the exact source and parent pins to Core, then reconciles the
operation through Core's independent readback. The PostgreSQL adapter
requires DungeonMind's postgres extra in the host.

A verified result carries `record_child` with the header and command
digests. The graph digest remains absent. A lost dispatch reply may resolve
through exact readback. If it cannot, return an unknown outcome for that
operation. After an acknowledged commit, distinguish unavailable verification
from integrity failure. None of these errors exposes usable object IDs.

## Read-only record recovery

For operation status, load the original sealed plan by its scoped operation
ID. Bind the original source command and current access checks, then call
`DungeonMindRecordCommitAuthority.read_prepared_change(prepared)`.
The lookup rechecks the plan and exact child through Core without dispatch.
It returns the same verified result as successful confirmation, even if
later edits have advanced the head. Check current visibility before display.

`None` means this read saw no receipt. A concurrent commit can still finish.
Keep an uncertain operation pending. A temporary outage raises
`RecordLookupUnavailable`. A conflicting operation raises
`PreparedChangeConflict`. Refusal or invalid data cannot produce a verified
result. A status request never starts a save or reserves a new identity.

### Withdrawal after publication

For a withdrawal, pass the original prepared change and retained admission
receipt to `DungeonMindRecordCommitAuthority.read_withdrawn_change`.
Core authenticates the source, withdrawal and original publication in
one authorized read. WorldKeeper checks the same child and complete
result bindings used for confirmation. The returned `WithdrawnChange`
pairs that historical commit with the withdrawal epoch. It supports
journal recovery, including a lost reply. Keep the result IDs internal.

For a referenced passage keep the original selection and receipt.
Core requires separate historical authorization after withdrawal.
A missing result cannot authorize dispatch. Access denial, an active
source or a damaged proof cannot establish a withdrawn save. Never use
this method to prepare a change or to establish current visibility.

### Confirming a scoped connection

Supply Core's `RecordLinkAdmission` to the record commit authority for
a single reviewed link requiring visible endpoints. This live policy is
separate from the sealed intent. Core applies it to the actual planned
edge under its publication locks, after checking for a prior receipt.
Historical recovery still requires the original authorized change and
source and does not create an edge.

Only a definite refusal from that locked selection yields
`RecordLinkRefused`. It gives no information about individual endpoints.
A general access failure, stale parent, conflicting identity or lost
reply retains its existing classification.

For a statement with named targets, supply Core's `RecordTargetAdmission`
alongside the selected passage. Construct the target pairs from the
reviewed roles and entity IDs, check them during preparation and pass
the same policy into confirmation. The record command carries both
the passage and the policy. Core checks the outgoing links and current
target visibility under lock. A passage alone grants no target access.

### Original admissions in a converted World

Use Core's verified `ConvertedPassageIntent` and the authorized selection
together. A distinct `ConvertedPassageProof` seals the original admission,
selected evidence, authority epoch and exact typed parent. The parent can
be the last converted revision or a newer record revision. A source command
cannot substitute for a selection. Keep the original admission receipt
for historical recovery after withdrawal. Only the new edit produces a
record child and requires the usual verified record commit.

This proof has its own plan field. Existing snapshot and ordinary record
plan digests remain unchanged. The coordinator never publishes a second
source and cannot infer permission to read or use the selected passage.

For an existing evidence extension in a converted World, pass Core's
`ConvertedExtensionIntent`. The `ConvertedExtensionProof` seals both the
original admission and the extension that introduced the span. Its
`converted_extension_v1` digest field is distinct from the original
passage proof. Confirmation requires the same extension ID on the
authorized selection. Keep the original receipt for withdrawal recovery.

## Passages added on record storage

For an extension published on record storage, use Core's
`RecordExtensionUse` with the approved selection. Pass the extension's
publication intent to preparation. Its command binds the original admission,
including a converted admission. The existing record proof seals that
publication separately from the reviewed parent header. Later parents
can cite the same passage. Confirmation checks the extension ID and the
single reviewed evidence witness, including the presence of a span.

The host owns the reviewed source epoch and current passage authorization.
Core rechecks both publications, the selected evidence and source authority
under lock. Keep the original admission receipt for separately authorized
read-only recovery after withdrawal. A snapshot extension still requires
its converted proof. No additional plan format or source write is needed.

## Several passages from one document

The record preparation adapter accepts Core's `DocumentPassageIntent`.
Its `DocumentPassageProof` binds the complete evidence digest, original
admission, authority epoch and parent envelope. Preparation rejects missing
passages, mixed source revisions and context-only evidence. Confirmation
requires Core's `RecordDocumentUse` with exactly those supporting IDs and
the same document selection. Core checks each original publication and
returns the verified child. Existing packet and proof types remain unchanged.

## PDF regions with optional text

For a reviewed selection that includes a public PDF region, use Core's
`PdfPassageIntent`. WorldKeeper seals the parent, authority epoch, selection
and evidence digests with `PdfPassageProof`. A PDF witness carries its
locator. The locator digest must match the evidence ID. Companion text
keeps its own source and span identities.

Confirmation requires the corresponding `RecordPdfUse`. WorldKeeper checks
the selected regions and companion identities before Core checks the
complete proof under lock. Existing document-only and snapshot plans keep
their original encoding.
