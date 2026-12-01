from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Protocol
from uuid import UUID

from src.domain.architecture_decision_outbox import ArchitectureDecisionOutboxEvent
from src.domain.architecture_decision_serialization import architecture_decision_from_dict
from src.domain.architecture_decisions import ArchitectureDecision


class ArchitectureDecisionMemoryProjector(Protocol):
    async def project_accepted(
        self, decision: ArchitectureDecision, *, expected_package_path: tuple[str, ...]
    ) -> UUID | None: ...
    async def project_revocation(self, decision: ArchitectureDecision) -> UUID | None: ...
    async def project_replacement(
        self,
        previous: ArchitectureDecision,
        replacement: ArchitectureDecision,
        *,
        expected_package_path: tuple[str, ...],
    ) -> UUID | None: ...


class ArchitectureDecisionOutboxStore(Protocol):
    async def claim_due(
        self, *, now: datetime, lease_until: datetime, limit: int
    ) -> list[ArchitectureDecisionOutboxEvent]: ...
    async def mark_processed(self, event_id: UUID, *, processed_at: datetime) -> None: ...
    async def mark_failed(
        self, event_id: UUID, *, error: str, available_at: datetime, max_attempts: int
    ) -> None: ...
    async def counts(self) -> dict[str, int]: ...


@dataclass(frozen=True, slots=True)
class OutboxProcessResult:
    claimed: int
    processed: int
    retried: int
    dead_lettered: int


class ArchitectureDecisionOutboxProcessor:
    def __init__(
        self,
        store: ArchitectureDecisionOutboxStore,
        projector: ArchitectureDecisionMemoryProjector,
        *,
        lease_seconds: int = 60,
        base_backoff_seconds: int = 2,
        max_backoff_seconds: int = 900,
        max_attempts: int = 12,
    ) -> None:
        if min(lease_seconds, base_backoff_seconds, max_backoff_seconds, max_attempts) < 1:
            raise ValueError("outbox timing and retry values must be positive")
        self._store, self._projector = store, projector
        self._lease = timedelta(seconds=lease_seconds)
        self._base, self._maximum, self._attempts = (
            base_backoff_seconds,
            max_backoff_seconds,
            max_attempts,
        )

    async def process_once(self, *, limit: int = 50) -> OutboxProcessResult:
        if limit < 1:
            raise ValueError("limit must be positive")
        now = datetime.now(UTC)
        events = await self._store.claim_due(now=now, lease_until=now + self._lease, limit=limit)
        done = retry = dead = 0
        for event in events:
            try:
                await self._deliver(event)
                await self._store.mark_processed(event.id, processed_at=datetime.now(UTC))
                done += 1
            except Exception as exc:  # noqa: BLE001
                delay = min(self._maximum, self._base * (2 ** max(0, event.attempts - 1)))
                await self._store.mark_failed(
                    event.id,
                    error=f"{type(exc).__name__}: {exc}"[:2000],
                    available_at=datetime.now(UTC) + timedelta(seconds=delay),
                    max_attempts=self._attempts,
                )
                if event.attempts >= self._attempts:
                    dead += 1
                else:
                    retry += 1
        return OutboxProcessResult(len(events), done, retry, dead)

    async def _deliver(self, event: ArchitectureDecisionOutboxEvent) -> None:
        data = event.payload
        if event.event_type == "accepted":
            await self._projector.project_accepted(
                architecture_decision_from_dict(data["decision"]),
                expected_package_path=tuple(data["expected_package_path"]),
            )
        elif event.event_type == "revoked":
            await self._projector.project_revocation(
                architecture_decision_from_dict(data["decision"])
            )
        elif event.event_type == "replaced":
            await self._projector.project_replacement(
                architecture_decision_from_dict(data["previous"]),
                architecture_decision_from_dict(data["replacement"]),
                expected_package_path=tuple(data["expected_package_path"]),
            )
        else:
            raise ValueError(f"unsupported outbox event type: {event.event_type}")
