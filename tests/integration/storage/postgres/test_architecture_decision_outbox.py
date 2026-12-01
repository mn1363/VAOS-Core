from __future__ import annotations

import asyncio
import os
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import asyncpg
import pytest
from src.domain.architecture_decision_outbox import ArchitectureDecisionOutboxEvent
from src.storage.base import StorageConnectionError
from src.storage.postgres.driver import (
    PostgresArchitectureDecisionStore,
    initialize_schema,
)
from src.storage.postgres.outbox import PostgresArchitectureDecisionOutboxStore
from tests.unit.storage._fixtures import make_architecture_decision

_DSN = os.getenv("VAOS_TEST_POSTGRES_DSN")
pytestmark = pytest.mark.skipif(not _DSN, reason="VAOS_TEST_POSTGRES_DSN is not configured")


async def _open_pool() -> asyncpg.Pool:
    assert _DSN is not None
    pool = await asyncpg.create_pool(_DSN, min_size=1, max_size=8)
    await initialize_schema(pool)
    async with pool.acquire() as connection:
        await connection.execute("TRUNCATE architecture_decision_outbox, architecture_decisions")
    return pool


def _event(index: int) -> ArchitectureDecisionOutboxEvent:
    return ArchitectureDecisionOutboxEvent(
        id=uuid4(),
        event_type="integration.test",
        aggregate_id=uuid4(),
        payload={"index": index},
    )


@pytest.mark.asyncio
async def test_live_postgres_commits_decision_and_outbox_together() -> None:
    pool = await _open_pool()
    try:
        store = PostgresArchitectureDecisionStore(pool)
        decision = make_architecture_decision()
        await store.add(decision)
        decision.accept(actor="integration-reviewer", rationale="Live PostgreSQL test", reference="IT-1")
        event = ArchitectureDecisionOutboxEvent.accepted(decision, expected_package_path=("src",))

        assert await store.compare_and_swap_with_outbox(
            decision, expected_version=1, event=event
        )
        persisted = await store.get(decision.id)
        assert persisted is not None and persisted.status.value == "accepted"
        async with pool.acquire() as connection:
            row = await connection.fetchrow(
                "SELECT status,event_type,aggregate_id FROM architecture_decision_outbox WHERE id=$1",
                str(event.id),
            )
        assert row is not None
        assert row["status"] == "pending"
        assert row["event_type"] == "accepted"
        assert row["aggregate_id"] == str(decision.id)
    finally:
        await pool.close()


@pytest.mark.asyncio
async def test_live_postgres_rolls_back_decision_when_outbox_insert_fails() -> None:
    pool = await _open_pool()
    try:
        store = PostgresArchitectureDecisionStore(pool)
        outbox = PostgresArchitectureDecisionOutboxStore(pool)
        decision = make_architecture_decision()
        await store.add(decision)
        decision.accept(actor="integration-reviewer", rationale="Rollback test", reference="IT-2")
        event = ArchitectureDecisionOutboxEvent.accepted(decision, expected_package_path=("src",))
        async with pool.acquire() as connection, connection.transaction():
            await outbox.enqueue_in_transaction(connection, event, created_at=datetime.now(UTC))

        with pytest.raises(StorageConnectionError, match="decision/outbox transaction failed"):
            await store.compare_and_swap_with_outbox(
                decision, expected_version=1, event=event
            )

        persisted = await store.get(decision.id)
        assert persisted is not None
        assert persisted.status.value == "proposed"
        assert persisted.version == 1
        assert await outbox.counts() == {"pending": 1}
    finally:
        await pool.close()


@pytest.mark.asyncio
async def test_live_postgres_workers_claim_disjoint_events_under_contention() -> None:
    pool = await _open_pool()
    try:
        store_a = PostgresArchitectureDecisionOutboxStore(pool)
        store_b = PostgresArchitectureDecisionOutboxStore(pool)
        now = datetime.now(UTC)
        events = [_event(index) for index in range(20)]
        async with pool.acquire() as connection, connection.transaction():
            for event in events:
                await store_a.enqueue_in_transaction(connection, event, created_at=now)

        claims = await asyncio.gather(
            store_a.claim_due(now=now, lease_until=now + timedelta(seconds=30), limit=20),
            store_b.claim_due(now=now, lease_until=now + timedelta(seconds=30), limit=20),
        )
        ids_a = {event.id for event in claims[0]}
        ids_b = {event.id for event in claims[1]}
        assert ids_a.isdisjoint(ids_b)
        assert ids_a | ids_b == {event.id for event in events}
    finally:
        await pool.close()


@pytest.mark.asyncio
async def test_live_postgres_skip_locked_and_expired_lease_recovery() -> None:
    pool = await _open_pool()
    try:
        store = PostgresArchitectureDecisionOutboxStore(pool)
        now = datetime.now(UTC)
        event = _event(1)
        async with pool.acquire() as connection, connection.transaction():
            await store.enqueue_in_transaction(connection, event, created_at=now)

        async with pool.acquire() as locker, locker.transaction():
            await locker.fetch(
                "SELECT id FROM architecture_decision_outbox WHERE id=$1 FOR UPDATE",
                str(event.id),
            )
            skipped = await store.claim_due(
                now=now, lease_until=now + timedelta(seconds=10), limit=1
            )
            assert skipped == []

        first = await store.claim_due(
            now=now, lease_until=now + timedelta(milliseconds=100), limit=1
        )
        assert [item.id for item in first] == [event.id]
        await asyncio.sleep(0.2)
        recovered = await store.claim_due(
            now=datetime.now(UTC),
            lease_until=datetime.now(UTC) + timedelta(seconds=10),
            limit=1,
        )
        assert [item.id for item in recovered] == [event.id]
        assert recovered[0].attempts == 2
    finally:
        await pool.close()


@pytest.mark.asyncio
async def test_live_postgres_retry_and_dead_letter_transitions() -> None:
    pool = await _open_pool()
    try:
        store = PostgresArchitectureDecisionOutboxStore(pool)
        now = datetime.now(UTC)
        event = _event(2)
        async with pool.acquire() as connection, connection.transaction():
            await store.enqueue_in_transaction(connection, event, created_at=now)

        claimed = await store.claim_due(
            now=now, lease_until=now + timedelta(seconds=10), limit=1
        )
        assert len(claimed) == 1
        await store.mark_failed(
            event.id,
            error="transient integration failure",
            available_at=now + timedelta(seconds=1),
            max_attempts=3,
        )
        assert await store.counts() == {"pending": 1}

        retry_now = now + timedelta(seconds=2)
        retried = await store.claim_due(
            now=retry_now, lease_until=retry_now + timedelta(seconds=10), limit=1
        )
        assert len(retried) == 1 and retried[0].attempts == 2
        await store.mark_failed(
            event.id,
            error="retry limit reached",
            available_at=retry_now,
            max_attempts=2,
        )
        assert await store.counts() == {"dead": 1}
    finally:
        await pool.close()

@pytest.mark.asyncio
async def test_live_postgres_replaces_accepted_decision_and_outbox_atomically() -> None:
    pool = await _open_pool()
    try:
        store = PostgresArchitectureDecisionStore(pool)
        old = make_architecture_decision()
        await store.add(old)
        old = await store.get(old.id)
        assert old is not None
        old.accept(actor="integration-reviewer", rationale="Initial approval", reference="IT-3")
        assert await store.compare_and_swap(old, expected_version=1)

        previous = await store.get(old.id)
        assert previous is not None
        replacement = make_architecture_decision()
        replacement.id = uuid4()
        replacement.repository_id = previous.repository_id
        replacement.accept(actor="integration-reviewer", rationale="Replacement approval", reference="IT-4")
        previous.supersede(
            replacement_id=replacement.id,
            actor="integration-reviewer",
            reason="Updated architecture",
            reference="IT-4",
        )
        event = ArchitectureDecisionOutboxEvent.replaced(
            previous, replacement, expected_package_path=("src",)
        )

        assert await store.replace_accepted_with_outbox(
            previous.id,
            expected_version=2,
            previous=previous,
            replacement=replacement,
            event=event,
        )
        saved_previous = await store.get(previous.id)
        saved_replacement = await store.get(replacement.id)
        assert saved_previous is not None and saved_previous.status.value == "superseded"
        assert saved_replacement is not None and saved_replacement.status.value == "accepted"
        async with pool.acquire() as connection:
            row = await connection.fetchrow(
                "SELECT status,event_type FROM architecture_decision_outbox WHERE id=$1",
                str(event.id),
            )
        assert row is not None and row["status"] == "pending"
        assert row["event_type"] == "replaced"
    finally:
        await pool.close()
