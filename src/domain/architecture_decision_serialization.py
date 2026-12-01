from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from src.domain.architecture_decisions import (
    ArchitectureDecision,
    ArchitectureDecisionStatus,
    ArchitectureDecisionTransition,
)


def architecture_decision_to_dict(entity: ArchitectureDecision) -> dict[str, Any]:
    """Serialize an architecture decision and its immutable transition history."""
    return {
        "id": str(entity.id),
        "created_at": entity.created_at.isoformat(),
        "updated_at": entity.updated_at.isoformat(),
        "repository_id": str(entity.repository_id),
        "title": entity.title,
        "context": entity.context,
        "decision": entity.decision,
        "proposed_by": entity.proposed_by,
        "status": str(entity.status),
        "proposed_at": entity.proposed_at.isoformat(),
        "decided_by": entity.decided_by,
        "decided_at": entity.decided_at.isoformat() if entity.decided_at else None,
        "decision_reference": entity.decision_reference,
        "rejection_reason": entity.rejection_reason,
        "supersedes_id": str(entity.supersedes_id) if entity.supersedes_id else None,
        "superseded_by_id": str(entity.superseded_by_id) if entity.superseded_by_id else None,
        "revoked_by": entity.revoked_by,
        "revoked_at": entity.revoked_at.isoformat() if entity.revoked_at else None,
        "revocation_reason": entity.revocation_reason,
        "version": entity.version,
        "history": [
            {
                "from_status": str(event.from_status),
                "to_status": str(event.to_status),
                "actor": event.actor,
                "reason": event.reason,
                "reference": event.reference,
                "occurred_at": event.occurred_at.isoformat(),
            }
            for event in entity.history
        ],
    }


def architecture_decision_from_dict(data: dict[str, Any]) -> ArchitectureDecision:
    """Reconstruct an architecture decision from its serialized representation."""
    return ArchitectureDecision(
        id=UUID(data["id"]),
        created_at=datetime.fromisoformat(data["created_at"]),
        updated_at=datetime.fromisoformat(data["updated_at"]),
        repository_id=UUID(data["repository_id"]),
        title=data["title"],
        context=data["context"],
        decision=data["decision"],
        proposed_by=data["proposed_by"],
        status=ArchitectureDecisionStatus(data["status"]),
        proposed_at=datetime.fromisoformat(data["proposed_at"]),
        decided_by=data["decided_by"],
        decided_at=datetime.fromisoformat(data["decided_at"]) if data["decided_at"] else None,
        decision_reference=data["decision_reference"],
        rejection_reason=data["rejection_reason"],
        supersedes_id=UUID(data["supersedes_id"]) if data["supersedes_id"] else None,
        superseded_by_id=UUID(data["superseded_by_id"]) if data["superseded_by_id"] else None,
        revoked_by=data["revoked_by"],
        revoked_at=datetime.fromisoformat(data["revoked_at"]) if data["revoked_at"] else None,
        revocation_reason=data["revocation_reason"],
        version=data["version"],
        history=tuple(
            [
                ArchitectureDecisionTransition(
                    from_status=ArchitectureDecisionStatus(event["from_status"]),
                    to_status=ArchitectureDecisionStatus(event["to_status"]),
                    actor=event["actor"],
                    reason=event["reason"],
                    reference=event["reference"],
                    occurred_at=datetime.fromisoformat(event["occurred_at"]),
                )
                for event in data["history"]
            ]
        ),
    )
