from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum, auto
from uuid import UUID

from src.core.exceptions import ValidationError
from src.domain.entities import Entity


class ArchitectureDecisionStatus(StrEnum):
    """Lifecycle state of a recorded architecture decision."""

    PROPOSED = auto()
    ACCEPTED = auto()
    REJECTED = auto()
    SUPERSEDED = auto()
    REVOKED = auto()


@dataclass(frozen=True, slots=True)
class ArchitectureDecisionTransition:
    """Immutable audit event for one architecture-decision state change."""

    from_status: ArchitectureDecisionStatus
    to_status: ArchitectureDecisionStatus
    actor: str
    reason: str
    reference: str
    occurred_at: datetime = field(default_factory=lambda: datetime.now(UTC))

    def __post_init__(self) -> None:
        for name, value in (
            ("actor", self.actor),
            ("reason", self.reason),
            ("reference", self.reference),
        ):
            if not value.strip():
                raise ValidationError(f"architecture decision transition {name} must not be empty")
        if self.occurred_at.tzinfo is None or self.occurred_at.utcoffset() is None:
            raise ValidationError(
                "architecture decision transition timestamp must be timezone-aware"
            )


@dataclass(eq=False, kw_only=True)
class ArchitectureDecision(Entity):
    """Auditable decision record, separate from findings and project memory."""

    repository_id: UUID
    title: str
    context: str
    decision: str
    proposed_by: str
    status: ArchitectureDecisionStatus = ArchitectureDecisionStatus.PROPOSED
    proposed_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    decided_by: str | None = None
    decided_at: datetime | None = None
    decision_reference: str | None = None
    rejection_reason: str | None = None
    supersedes_id: UUID | None = None
    superseded_by_id: UUID | None = None
    revoked_by: str | None = None
    revoked_at: datetime | None = None
    revocation_reason: str | None = None
    version: int = 1
    history: tuple[ArchitectureDecisionTransition, ...] = ()

    def __post_init__(self) -> None:
        for name, value in (
            ("title", self.title),
            ("context", self.context),
            ("decision", self.decision),
            ("proposed_by", self.proposed_by),
        ):
            if not value.strip():
                raise ValidationError(f"ArchitectureDecision.{name} must not be empty")
        if self.version < 1:
            raise ValidationError("ArchitectureDecision.version must be at least 1")
        for name, timestamp in (
            ("proposed_at", self.proposed_at),
            ("decided_at", self.decided_at),
            ("revoked_at", self.revoked_at),
        ):
            if timestamp is not None and (
                timestamp.tzinfo is None or timestamp.utcoffset() is None
            ):
                raise ValidationError(f"ArchitectureDecision.{name} must be timezone-aware")
        if self.status is ArchitectureDecisionStatus.ACCEPTED and (
            not self.decided_by or not self.decided_at or not self.decision_reference
        ):
            raise ValidationError("accepted decisions require decision provenance")
        if self.status is ArchitectureDecisionStatus.REJECTED and (
            not self.decided_by
            or not self.decided_at
            or not self.decision_reference
            or not self.rejection_reason
        ):
            raise ValidationError("rejected decisions require complete review provenance")
        if self.status is ArchitectureDecisionStatus.SUPERSEDED and (
            not self.superseded_by_id or self.superseded_by_id == self.id
        ):
            raise ValidationError("superseded decisions require a different replacement id")
        if self.status is ArchitectureDecisionStatus.REVOKED and (
            not self.decided_by
            or not self.decided_at
            or not self.decision_reference
            or not self.revoked_by
            or not self.revoked_at
            or not self.revocation_reason
        ):
            raise ValidationError("revoked decisions require approval and revocation provenance")
        if self.supersedes_id == self.id:
            raise ValidationError("an architecture decision cannot supersede itself")

    def _record_transition(
        self, target: ArchitectureDecisionStatus, *, actor: str, reason: str, reference: str
    ) -> None:
        if not actor.strip() or not reason.strip() or not reference.strip():
            raise ValidationError("decision transition requires actor, reason, and reference")
        previous = self.status
        event = ArchitectureDecisionTransition(
            from_status=previous,
            to_status=target,
            actor=actor.strip(),
            reason=reason.strip(),
            reference=reference.strip(),
        )
        self.status = target
        self.history = (*self.history, event)
        self.version += 1
        self.touch()

    def accept(self, *, actor: str, rationale: str, reference: str) -> None:
        """Accept a proposal with explicit approver and evidence reference."""
        if self.status is not ArchitectureDecisionStatus.PROPOSED:
            raise ValidationError(f"cannot accept decision in status '{self.status}'")
        self._record_transition(
            ArchitectureDecisionStatus.ACCEPTED, actor=actor, reason=rationale, reference=reference
        )
        self.decided_by, self.decided_at = actor.strip(), datetime.now(UTC)
        self.decision_reference = reference.strip()

    def reject(self, *, actor: str, reason: str, reference: str) -> None:
        """Reject a proposal and retain the reason and review reference."""
        if self.status is not ArchitectureDecisionStatus.PROPOSED:
            raise ValidationError(f"cannot reject decision in status '{self.status}'")
        self._record_transition(
            ArchitectureDecisionStatus.REJECTED, actor=actor, reason=reason, reference=reference
        )
        self.decided_by, self.decided_at = actor.strip(), datetime.now(UTC)
        self.decision_reference, self.rejection_reason = reference.strip(), reason.strip()

    def supersede(self, *, replacement_id: UUID, actor: str, reason: str, reference: str) -> None:
        """Mark an accepted decision as superseded by a new decision record."""
        if self.status is not ArchitectureDecisionStatus.ACCEPTED:
            raise ValidationError("only accepted decisions can be superseded")
        if replacement_id == self.id:
            raise ValidationError("a decision cannot supersede itself")
        self._record_transition(
            ArchitectureDecisionStatus.SUPERSEDED, actor=actor, reason=reason, reference=reference
        )
        self.superseded_by_id = replacement_id

    def revoke(self, *, actor: str, reason: str, reference: str) -> None:
        """Revoke an accepted decision without deleting its audit history."""
        if self.status is not ArchitectureDecisionStatus.ACCEPTED:
            raise ValidationError("only accepted decisions can be revoked")
        self._record_transition(
            ArchitectureDecisionStatus.REVOKED, actor=actor, reason=reason, reference=reference
        )
        self.revoked_by, self.revoked_at = actor.strip(), datetime.now(UTC)
        self.revocation_reason = reason.strip()
