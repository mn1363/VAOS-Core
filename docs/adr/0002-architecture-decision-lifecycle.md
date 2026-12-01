# ADR-0002: Architecture decision lifecycle and persistence

- Status: Accepted
- Date: 2026-11-28

## Context

VAOS stores approved architecture constraints as advisory memory records. Those records support analyzer context, but they do not define a complete decision workflow. An analysis finding is an observation, a memory record is contextual knowledge, and an architecture decision is a governance record with an accountable proposer, an explicit review outcome, and an audit trail. Treating these concepts as interchangeable could allow unreviewed analysis output to become policy.

The decision lifecycle must preserve rejected and superseded history. It must also prevent concurrent reviewers from silently overwriting one another.

## Decision

Introduce `ArchitectureDecision` as a separate domain aggregate and `ArchitectureDecisionStore` as its persistence port. A new decision starts in `PROPOSED`. Supported states are `ACCEPTED`, `REJECTED`, `SUPERSEDED`, and `REVOKED`.

Allowed transitions:

- `PROPOSED -> ACCEPTED`
- `PROPOSED -> REJECTED`
- `ACCEPTED -> SUPERSEDED`
- `ACCEPTED -> REVOKED`

All transitions require an actor, a non-empty reason, and a reference. Acceptance and rejection retain the reviewer and decision timestamp. Supersede retains the replacement decision ID. Revocation retains its actor, timestamp, and reason. No terminal state can be reopened; a new proposal is required.

Every aggregate has a monotonically increasing version and an append-only transition history. Persistence adapters must expose an atomic compare-and-swap operation using the expected version. A failed version comparison is a conflict, not a successful update.

Architecture decisions remain separate from `Finding`, `AnalysisArtifact`, and `MemoryRecord`. Only an explicit acceptance workflow may create or update approved architecture memory. Findings and analyzer output must never accept a decision automatically.


## Atomic replacement

Replacing an accepted decision is one persistence operation. The operation marks the previous decision as `SUPERSEDED` and inserts the new accepted decision in the same atomic unit. If the previous version is stale or the replacement ID already exists, neither record changes.

- Filesystem uses one process-locked collection rewrite and atomic file replacement.
- SQLite uses one `BEGIN IMMEDIATE` transaction. A failed conditional update or duplicate insert rolls back the transaction.
- PostgreSQL uses one database transaction. A failed conditional update or duplicate insert rolls back both changes.

The application service validates repository ownership, creates the replacement approval event, and records the reciprocal supersession links before it calls the atomic store operation.

## Consequences

- Governance state and analysis evidence have separate domain contracts.
- Rejected, superseded, and revoked decisions remain queryable.
- All adapters must provide equivalent optimistic-concurrency semantics.
- Existing architecture memory remains compatible during migration and is not silently reclassified as a decision record.
- The application service coordinates proposal, review, revocation, and atomic replacement. Approved-memory projection remains a separate explicit integration; analysis findings are not promoted automatically.

## Validation

Domain and application tests cover allowed transitions, invalid transitions, provenance, audit events, version conflicts, and replacement behavior. Adapter tests cover atomic replacement and rollback. A live PostgreSQL smoke test verifies the transaction against the database.
