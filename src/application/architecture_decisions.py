from uuid import UUID

from src.core.exceptions import NotFoundError, ValidationError
from src.domain.architecture_decisions import ArchitectureDecision
from src.domain.interfaces import ArchitectureDecisionStore


class ArchitectureDecisionService:
    """Coordinate architecture-decision use cases through an injected store."""

    def __init__(self, store: ArchitectureDecisionStore) -> None:
        self._store = store

    async def propose(self, decision: ArchitectureDecision) -> ArchitectureDecision:
        """Persist a new proposal with no prior lifecycle history."""
        if decision.version != 1 or decision.history:
            raise ValidationError("new decisions must start at version one without history")
        await self._store.add(decision)
        return decision

    async def get(self, decision_id: UUID) -> ArchitectureDecision:
        """Get one decision or raise NotFoundError."""
        decision = await self._store.get(decision_id)
        if decision is None:
            raise NotFoundError(f"architecture decision '{decision_id}' was not found")
        return decision

    async def list_by_repository(self, repository_id: UUID) -> list[ArchitectureDecision]:
        """List all decisions for a repository."""
        return await self._store.list_by_repository(repository_id)

    async def accept(
        self,
        decision_id: UUID,
        *,
        expected_version: int,
        actor: str,
        rationale: str,
        reference: str,
        outbox_event: object | None = None,
    ) -> ArchitectureDecision:
        """Accept a proposal using optimistic concurrency control."""
        decision = await self._target(decision_id, expected_version)
        decision.accept(actor=actor, rationale=rationale, reference=reference)
        event = outbox_event(decision) if callable(outbox_event) else outbox_event
        await self._save(decision, expected_version, outbox_event=event)
        return decision

    async def reject(
        self, decision_id: UUID, *, expected_version: int, actor: str, reason: str, reference: str
    ) -> ArchitectureDecision:
        """Reject a proposal and retain review provenance."""
        decision = await self._target(decision_id, expected_version)
        decision.reject(actor=actor, reason=reason, reference=reference)
        await self._save(decision, expected_version)
        return decision

    async def revoke(
        self,
        decision_id: UUID,
        *,
        expected_version: int,
        actor: str,
        reason: str,
        reference: str,
        outbox_event: object | None = None,
    ) -> ArchitectureDecision:
        """Revoke an accepted decision and retain its audit trail."""
        decision = await self._target(decision_id, expected_version)
        decision.revoke(actor=actor, reason=reason, reference=reference)
        event = outbox_event(decision) if callable(outbox_event) else outbox_event
        await self._save(decision, expected_version, outbox_event=event)
        return decision

    async def replace(
        self,
        previous_id: UUID,
        replacement: ArchitectureDecision,
        *,
        expected_version: int,
        actor: str,
        rationale: str,
        reason: str,
        reference: str,
        outbox_event: object | None = None,
    ) -> ArchitectureDecision:
        """Atomically approve a replacement and supersede the prior decision."""
        previous = await self._target(previous_id, expected_version)
        if previous.repository_id != replacement.repository_id:
            raise ValidationError("replacement decision must belong to the same repository")
        if replacement.id == previous.id:
            raise ValidationError("replacement decision must have a different identifier")
        if (
            replacement.version != 1
            or replacement.history
            or replacement.status.value != "proposed"
        ):
            raise ValidationError("replacement must start as a new version-one proposal")
        replacement.supersedes_id = previous.id
        replacement.accept(actor=actor, rationale=rationale, reference=reference)
        previous.supersede(
            replacement_id=replacement.id, actor=actor, reason=reason, reference=reference
        )
        event = outbox_event(previous, replacement) if callable(outbox_event) else outbox_event
        atomic_replace = (
            getattr(self._store, "replace_accepted_with_outbox", None)
            if event is not None
            else None
        )
        saved = (
            await atomic_replace(
                previous_id,
                expected_version=expected_version,
                previous=previous,
                replacement=replacement,
                event=event,
            )
            if atomic_replace
            else await self._store.replace_accepted(
                previous_id,
                expected_version=expected_version,
                previous=previous,
                replacement=replacement,
            )
        )
        if not saved:
            raise ValidationError("decision replacement conflict; neither decision was changed")
        return replacement

    async def _target(self, decision_id: UUID, expected_version: int) -> ArchitectureDecision:
        if expected_version < 1:
            raise ValidationError("expected_version must be at least one")
        decision = await self.get(decision_id)
        if decision.version != expected_version:
            raise ValidationError(
                f"architecture decision version conflict: expected {expected_version}, found {decision.version}"
            )
        return decision

    async def _save(
        self,
        decision: ArchitectureDecision,
        expected_version: int,
        *,
        outbox_event: object | None = None,
    ) -> None:
        atomic = (
            getattr(self._store, "compare_and_swap_with_outbox", None)
            if outbox_event is not None
            else None
        )
        saved = (
            await atomic(decision, expected_version=expected_version, event=outbox_event)
            if atomic
            else await self._store.compare_and_swap(decision, expected_version=expected_version)
        )
        if not saved:
            raise ValidationError(
                "architecture decision changed during transition; reload and retry"
            )
