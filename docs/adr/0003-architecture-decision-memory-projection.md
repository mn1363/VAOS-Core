# ADR 0003: Architecture Decision Memory Projection

- Status: Accepted
- Date: 2026-11-29
- Decision owners: VAOS-Core maintainers

## Context

VAOS-Core stores auditable architecture decisions separately from approved
architecture memory. A decision has a lifecycle and review provenance. Memory
records have their own scope, eligibility rules, and lifecycle. Analyzer output
and source findings are not approvals.

The decision store and memory store use separate persistence contracts. They
do not share a transaction boundary.

## Decision

Use `ArchitectureDecisionMemoryProjector` as the explicit projection boundary.
`ArchitectureDecisionService` can receive this projector as an optional
dependency. When configured, acceptance, replacement, and revocation invoke
the corresponding projection after the decision-store operation succeeds.

Projection rules:

1. Only `ACCEPTED` decisions can create active approved architecture memory.
2. The caller must provide an explicit `expected_package_path`. The projector
   does not infer a package scope from free-form decision text.
3. The memory record ID is the decision ID. The record retains repository
   ownership, decision title, context, text, version, approver, approval time,
   and approval reference.
4. Rejected and proposed decisions do not create approved memory.
5. Replacements supersede the old memory record and create the new active
   record through the memory store's atomic replacement operation.
6. Revocation changes the memory status to `revoked`; it does not delete the
   record or its provenance.
7. Repeated projection calls are idempotent when the stored projection matches
   the decision. A conflicting ID or active scope is rejected.

## Failure and recovery

A decision transition commits before its memory projection starts. A projection
failure therefore does not roll back the decision. The caller receives the
projection error and must retry the matching projector operation with the
persisted decision and the same explicit package scope.

This is a deliberate first integration boundary. It avoids claiming atomicity
across two independent stores. A transactional outbox can be added later if
automatic background delivery and durable retry scheduling become requirements.

## Consequences

- Accepted decisions become available to the architecture analyzer only after
  successful projection.
- The explicit package path prevents the projector from guessing a policy scope.
- Projection metadata makes each memory record traceable to its source decision.
- Reconciliation is possible by re-running projection for a persisted decision.
- Analysis findings remain separate and cannot enter approved memory by
  themselves.
