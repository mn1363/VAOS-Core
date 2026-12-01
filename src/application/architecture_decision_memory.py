from __future__ import annotations

from collections.abc import Sequence
from typing import Any
from uuid import UUID

from src.domain.architecture_decisions import ArchitectureDecision, ArchitectureDecisionStatus
from src.memory.base import MemoryRecord, MemoryStore
from src.memory.contracts import (
    create_architecture_memory_record,
    has_architecture_approval_provenance,
)
from src.memory.lifecycle import revoke_architecture_memory, supersede_architecture_memory


class ArchitectureDecisionMemoryProjector:
    """Project explicitly accepted decisions into approved architecture memory.

    Decision and memory stores have separate transaction boundaries. Call this
    projector after a successful decision transition and retry it when projection
    fails. Stable decision IDs and replay checks make these operations idempotent.
    """

    def __init__(self, store: MemoryStore) -> None:
        self._store = store

    async def project_accepted(
        self, decision: ArchitectureDecision, *, expected_package_path: Sequence[str]
    ) -> UUID | None:
        """Create active memory only for an accepted decision with explicit scope."""
        if decision.status is not ArchitectureDecisionStatus.ACCEPTED:
            return None
        record = self._record_for(decision, expected_package_path=expected_package_path)
        existing = await self._store.get(decision.id)
        if existing is not None:
            self._require_same_projection(existing, record)
            return existing.id
        try:
            created = await self._store.create_if_no_active_scope_conflict(record)
        except ValueError:
            existing = await self._store.get(decision.id)
            if existing is not None:
                self._require_same_projection(existing, record)
                return existing.id
            raise
        if not created:
            existing = await self._store.get(decision.id)
            if existing is not None:
                self._require_same_projection(existing, record)
                return existing.id
            raise ValueError(
                "an active architecture memory record already owns this repository and package scope"
            )
        return record.id

    async def project_replacement(
        self,
        previous: ArchitectureDecision,
        replacement: ArchitectureDecision,
        *,
        expected_package_path: Sequence[str],
    ) -> UUID:
        """Project a completed decision replacement, with safe retry behavior."""
        if previous.status is not ArchitectureDecisionStatus.SUPERSEDED:
            raise ValueError("previous decision must be superseded")
        if replacement.status is not ArchitectureDecisionStatus.ACCEPTED:
            raise ValueError("replacement decision must be accepted")
        if (
            previous.repository_id != replacement.repository_id
            or previous.superseded_by_id != replacement.id
            or replacement.supersedes_id != previous.id
        ):
            raise ValueError("decision replacement links or repository do not match")
        event = previous.history[-1] if previous.history else None
        if event is None or event.to_status is not ArchitectureDecisionStatus.SUPERSEDED:
            raise ValueError("superseded decision has no matching audit event")

        new_record = self._record_for(replacement, expected_package_path=expected_package_path)
        old_record = await self._store.get(previous.id)
        if old_record is None:
            await self._create_or_confirm(new_record)
            return replacement.id

        if old_record.metadata.get("status") == "superseded":
            current_new = await self._store.get(replacement.id)
            if current_new is None:
                raise ValueError("memory replacement is missing after prior supersession")
            lifecycle = current_new.metadata.get("lifecycle")
            if not isinstance(lifecycle, dict) or lifecycle.get("supersedes_record_id") != str(
                previous.id
            ):
                raise ValueError("existing memory replacement does not match the decision link")
            self._require_same_projection(current_new, new_record)
            return replacement.id

        if old_record.metadata.get("status") != "active":
            raise ValueError("previous architecture memory is not active")
        await supersede_architecture_memory(
            self._store,
            current_record_id=previous.id,
            replacement=new_record,
            actor=event.actor,
            reason=event.reason,
            reference=event.reference,
        )
        return replacement.id

    async def project_revocation(self, decision: ArchitectureDecision) -> UUID | None:
        """Deactivate memory for a revoked decision while retaining its audit record."""
        if decision.status is not ArchitectureDecisionStatus.REVOKED:
            return None
        record = await self._store.get(decision.id)
        if record is None:
            return None
        if record.metadata.get("status") == "revoked":
            lifecycle = record.metadata.get("lifecycle")
            if (
                isinstance(lifecycle, dict)
                and lifecycle.get("actor") == decision.revoked_by
                and lifecycle.get("reason") == decision.revocation_reason
                and lifecycle.get("reference") == decision.decision_reference
            ):
                return record.id
            raise ValueError("existing memory revocation does not match the decision")
        if (
            not decision.revoked_by
            or not decision.revocation_reason
            or not decision.decision_reference
        ):
            raise ValueError("revoked decision is missing revocation provenance")
        await revoke_architecture_memory(
            self._store,
            record_id=decision.id,
            actor=decision.revoked_by,
            reason=decision.revocation_reason,
            reference=decision.decision_reference,
        )
        return record.id

    async def _create_or_confirm(self, record: MemoryRecord) -> None:
        try:
            created = await self._store.create_if_no_active_scope_conflict(record)
        except ValueError:
            existing = await self._store.get(record.id)
            if existing is not None:
                self._require_same_projection(existing, record)
                return
            raise
        if created:
            return
        existing = await self._store.get(record.id)
        if existing is not None:
            self._require_same_projection(existing, record)
            return
        raise ValueError("an active architecture memory record already owns this scope")

    @staticmethod
    def _record_for(
        decision: ArchitectureDecision, *, expected_package_path: Sequence[str]
    ) -> MemoryRecord:
        if decision.status is not ArchitectureDecisionStatus.ACCEPTED:
            raise ValueError("only accepted decisions can be projected")
        if not decision.decided_by or not decision.decided_at or not decision.decision_reference:
            raise ValueError("accepted decision is missing approval provenance")
        record = create_architecture_memory_record(
            record_id=decision.id,
            memory_type="architecture_decision",
            expected_package_path=tuple(expected_package_path),
            approved_by=decision.decided_by,
            approval_source="architecture_decision",
            approval_reference=decision.decision_reference,
            approved_at=decision.decided_at,
            entity_id=decision.repository_id,
        )
        metadata: dict[str, Any] = dict(record.metadata)
        metadata["decision_projection"] = {
            "decision_id": str(decision.id),
            "decision_version": decision.version,
            "title": decision.title,
            "context": decision.context,
            "decision": decision.decision,
            "proposed_by": decision.proposed_by,
            "supersedes_id": str(decision.supersedes_id) if decision.supersedes_id else None,
        }
        return MemoryRecord(
            id=record.id,
            memory_type=record.memory_type,
            content=dict(record.content),
            metadata=metadata,
            entity_id=record.entity_id,
            created_at=record.created_at,
            updated_at=record.updated_at,
        )

    @staticmethod
    def _require_same_projection(existing: MemoryRecord, expected: MemoryRecord) -> None:
        projection = existing.metadata.get("decision_projection")
        expected_projection = expected.metadata.get("decision_projection")
        if (
            existing.memory_type != expected.memory_type
            or existing.entity_id != expected.entity_id
            or existing.content != expected.content
            or projection != expected_projection
            or existing.metadata.get("status") != "active"
            or not has_architecture_approval_provenance(existing)
        ):
            raise ValueError(
                "existing memory record conflicts with the accepted architecture decision"
            )
