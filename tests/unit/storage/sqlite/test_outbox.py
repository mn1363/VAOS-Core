from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from src.application.architecture_decision_outbox import ArchitectureDecisionOutboxProcessor
from src.domain.architecture_decisions import ArchitectureDecision, ArchitectureDecisionStatus
from src.storage.sqlite.driver import close_connection, initialize_schema, open_connection
from src.storage.sqlite.outbox import SqliteArchitectureDecisionOutboxStore


class _Projector:
    def __init__(self) -> None:
        self.accepted: list[ArchitectureDecision] = []

    async def project_accepted(
        self, decision: ArchitectureDecision, *, expected_package_path: tuple[str, ...]
    ) -> None:
        assert expected_package_path == ("src", "domain")
        self.accepted.append(decision)

    async def project_revocation(self, decision: ArchitectureDecision) -> None:
        raise AssertionError("unexpected revocation")

    async def project_replacement(
        self,
        previous: ArchitectureDecision,
        replacement: ArchitectureDecision,
        *,
        expected_package_path: tuple[str, ...],
    ) -> None:
        raise AssertionError("unexpected replacement")


@pytest.mark.asyncio
async def test_outbox_recovers_and_processes_claimed_event_after_crash(
    tmp_path: Path,
) -> None:
    database_path = tmp_path / "outbox-recovery.db"
    first_connection = open_connection(str(database_path))
    await initialize_schema(first_connection)
    first_store = SqliteArchitectureDecisionOutboxStore(first_connection)

    now = datetime.now(UTC)
    decision = ArchitectureDecision(
        id=uuid4(),
        repository_id=uuid4(),
        title="Durable decision",
        context="The worker can stop during delivery.",
        decision="Recover pending events after their lease expires.",
        proposed_by="test",
        status=ArchitectureDecisionStatus.ACCEPTED,
        decided_by="reviewer",
        decided_at=now,
        decision_reference="ADR-RECOVERY-1",
        version=2,
    )
    from src.domain.architecture_decision_outbox import ArchitectureDecisionOutboxEvent

    event = ArchitectureDecisionOutboxEvent.accepted(
        decision, expected_package_path=("src", "domain")
    )
    first_connection.connection.execute("BEGIN IMMEDIATE")
    first_store.enqueue_in_transaction(event, created_at=now)
    first_connection.connection.commit()

    # The first process claims the event, then dies before it can project or acknowledge it.
    claimed = await first_store.claim_due(
        now=now,
        lease_until=now + timedelta(seconds=0.1),
        limit=10,
    )
    assert [item.id for item in claimed] == [event.id]
    assert claimed[0].attempts == 1
    await close_connection(first_connection)

    # A new process cannot steal the live lease. It can recover the event after expiry.
    second_connection = open_connection(str(database_path))
    await initialize_schema(second_connection)
    second_store = SqliteArchitectureDecisionOutboxStore(second_connection)
    not_yet_due = await second_store.claim_due(
        now=datetime.now(UTC),
        lease_until=datetime.now(UTC) + timedelta(seconds=1),
        limit=10,
    )
    assert not_yet_due == []

    await asyncio.sleep(0.12)
    projector = _Projector()
    processor = ArchitectureDecisionOutboxProcessor(second_store, projector)
    result = await processor.process_once()

    assert (result.claimed, result.processed, result.retried, result.dead_lettered) == (1, 1, 0, 0)
    assert len(projector.accepted) == 1
    assert projector.accepted[0].id == decision.id
    assert await second_store.counts() == {"processed": 1}
    await close_connection(second_connection)


class _AlwaysFailProjector:
    async def project_accepted(self, decision, *, expected_package_path):
        raise RuntimeError("temporary projection failure")

    async def project_revocation(self, decision):
        raise AssertionError("unexpected revocation")

    async def project_replacement(self, previous, replacement, *, expected_package_path):
        raise AssertionError("unexpected replacement")


@pytest.mark.asyncio
async def test_outbox_retries_with_backoff_then_moves_to_dead_letter(tmp_path: Path) -> None:
    database_path = tmp_path / "outbox-retry.db"
    connection = open_connection(str(database_path))
    await initialize_schema(connection)
    store = SqliteArchitectureDecisionOutboxStore(connection)
    now = datetime.now(UTC)
    decision = ArchitectureDecision(
        id=uuid4(),
        repository_id=uuid4(),
        title="Retry decision",
        context="Projection can fail.",
        decision="Retry safely.",
        proposed_by="test",
        status=ArchitectureDecisionStatus.ACCEPTED,
        decided_by="reviewer",
        decided_at=now,
        decision_reference="ADR-RETRY-1",
        version=2,
    )
    from src.domain.architecture_decision_outbox import ArchitectureDecisionOutboxEvent

    event = ArchitectureDecisionOutboxEvent.accepted(
        decision, expected_package_path=("src", "domain")
    )
    connection.connection.execute("BEGIN IMMEDIATE")
    store.enqueue_in_transaction(event, created_at=now)
    connection.connection.commit()
    processor = ArchitectureDecisionOutboxProcessor(
        store,
        _AlwaysFailProjector(),
        base_backoff_seconds=1,
        max_backoff_seconds=4,
        max_attempts=3,
    )

    first = await processor.process_once()
    first_row = connection.connection.execute(
        "SELECT status,attempts,available_at,last_error FROM architecture_decision_outbox WHERE id=?",
        (str(event.id),),
    ).fetchone()
    assert (first.claimed, first.processed, first.retried, first.dead_lettered) == (1, 0, 1, 0)
    assert first_row["status"] == "pending" and first_row["attempts"] == 1
    assert first_row["last_error"] == "RuntimeError: temporary projection failure"

    not_due = await processor.process_once()
    assert not_due.claimed == 0

    # Advance the persisted retry schedule without waiting in real time.
    connection.connection.execute(
        "UPDATE architecture_decision_outbox SET available_at=? WHERE id=?",
        ((datetime.now(UTC) - timedelta(seconds=1)).isoformat(), str(event.id)),
    )
    connection.connection.commit()
    second = await processor.process_once()
    second_row = connection.connection.execute(
        "SELECT status,attempts,available_at FROM architecture_decision_outbox WHERE id=?",
        (str(event.id),),
    ).fetchone()
    assert (second.claimed, second.retried, second.dead_lettered) == (1, 1, 0)
    assert second_row["status"] == "pending" and second_row["attempts"] == 2
    second_due = datetime.fromisoformat(second_row["available_at"])
    assert second_due > datetime.now(UTC) + timedelta(seconds=1)

    connection.connection.execute(
        "UPDATE architecture_decision_outbox SET available_at=? WHERE id=?",
        ((datetime.now(UTC) - timedelta(seconds=1)).isoformat(), str(event.id)),
    )
    connection.connection.commit()
    third = await processor.process_once()
    final_row = connection.connection.execute(
        "SELECT status,attempts,last_error FROM architecture_decision_outbox WHERE id=?",
        (str(event.id),),
    ).fetchone()
    assert (third.claimed, third.retried, third.dead_lettered) == (1, 0, 1)
    assert final_row["status"] == "dead" and final_row["attempts"] == 3
    assert await store.counts() == {"dead": 1}
    await close_connection(connection)


@pytest.mark.asyncio
async def test_outbox_redelivery_does_not_duplicate_memory_projection(tmp_path: Path) -> None:
    from src.application.architecture_decision_memory import ArchitectureDecisionMemoryProjector
    from src.domain.architecture_decision_outbox import ArchitectureDecisionOutboxEvent
    from src.memory.base import MemoryQuery
    from src.storage.filesystem.memory import FilesystemMemoryStore

    database_path = tmp_path / "outbox-redelivery.db"
    connection = open_connection(str(database_path))
    await initialize_schema(connection)
    store = SqliteArchitectureDecisionOutboxStore(connection)
    memory_store = FilesystemMemoryStore(tmp_path / "memory")
    projector = ArchitectureDecisionMemoryProjector(memory_store)
    now = datetime.now(UTC)
    decision = ArchitectureDecision(
        id=uuid4(),
        repository_id=uuid4(),
        title="Idempotent projection",
        context="The acknowledgement can fail after projection.",
        decision="Use stable IDs and replay checks.",
        proposed_by="test",
        status=ArchitectureDecisionStatus.ACCEPTED,
        decided_by="reviewer",
        decided_at=now,
        decision_reference="ADR-IDEMPOTENT-1",
        version=2,
    )
    event = ArchitectureDecisionOutboxEvent.accepted(
        decision, expected_package_path=("src", "domain")
    )
    connection.connection.execute("BEGIN IMMEDIATE")
    store.enqueue_in_transaction(event, created_at=now)
    connection.connection.commit()

    class FailFirstAcknowledgement:
        def __init__(self):
            self.failed = False

        async def claim_due(self, **kwargs):
            return await store.claim_due(**kwargs)

        async def mark_failed(self, *args, **kwargs):
            return await store.mark_failed(*args, **kwargs)

        async def counts(self):
            return await store.counts()

        async def mark_processed(self, *args, **kwargs):
            if not self.failed:
                self.failed = True
                raise RuntimeError("simulated acknowledgement failure")
            return await store.mark_processed(*args, **kwargs)

    wrapped_store = FailFirstAcknowledgement()
    processor = ArchitectureDecisionOutboxProcessor(
        wrapped_store, projector, base_backoff_seconds=1, max_attempts=3
    )
    first = await processor.process_once()
    assert (first.processed, first.retried) == (0, 1)
    assert await memory_store.exists(decision.id)

    connection.connection.execute(
        "UPDATE architecture_decision_outbox SET available_at=? WHERE id=?",
        ((datetime.now(UTC) - timedelta(seconds=1)).isoformat(), str(event.id)),
    )
    connection.connection.commit()
    second = await processor.process_once()
    assert (second.processed, second.retried) == (1, 0)
    records = await memory_store.query(MemoryQuery(memory_type="architecture_decision"))
    assert records.record_count == 1
    assert await store.counts() == {"processed": 1}
    await memory_store.aclose()
    await close_connection(connection)
