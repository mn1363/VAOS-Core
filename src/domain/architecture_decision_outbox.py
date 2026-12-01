from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID, uuid5

from src.domain.architecture_decision_serialization import architecture_decision_to_dict
from src.domain.architecture_decisions import ArchitectureDecision

_NAMESPACE = UUID("f5b0d7b4-7f6a-4f4a-9a9d-4c7a2c6e8b10")


@dataclass(frozen=True, slots=True)
class ArchitectureDecisionOutboxEvent:
    id: UUID
    event_type: str
    aggregate_id: UUID
    payload: dict[str, Any]
    attempts: int = 0
    available_at: datetime | None = None
    created_at: datetime | None = None
    last_error: str | None = None

    @classmethod
    def accepted(
        cls, decision: ArchitectureDecision, *, expected_package_path: tuple[str, ...]
    ) -> ArchitectureDecisionOutboxEvent:
        return cls(
            uuid5(_NAMESPACE, f"accepted:{decision.id}:{decision.version}"),
            "accepted",
            decision.id,
            {
                "decision": architecture_decision_to_dict(decision),
                "expected_package_path": list(expected_package_path),
            },
        )

    @classmethod
    def revoked(cls, decision: ArchitectureDecision) -> ArchitectureDecisionOutboxEvent:
        return cls(
            uuid5(_NAMESPACE, f"revoked:{decision.id}:{decision.version}"),
            "revoked",
            decision.id,
            {"decision": architecture_decision_to_dict(decision)},
        )

    @classmethod
    def replaced(
        cls,
        previous: ArchitectureDecision,
        replacement: ArchitectureDecision,
        *,
        expected_package_path: tuple[str, ...],
    ) -> ArchitectureDecisionOutboxEvent:
        return cls(
            uuid5(
                _NAMESPACE,
                f"replaced:{previous.id}:{previous.version}:{replacement.id}:{replacement.version}",
            ),
            "replaced",
            previous.id,
            {
                "previous": architecture_decision_to_dict(previous),
                "replacement": architecture_decision_to_dict(replacement),
                "expected_package_path": list(expected_package_path),
            },
        )
