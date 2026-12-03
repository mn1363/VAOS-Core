"""Shared lease and retry contracts for relational outbox stores."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
import pytest_asyncio
from src.domain.architecture_decision_outbox import ArchitectureDecisionOutboxEvent
from src.storage.sqlite.driver import close_connection, open_connection
from src.storage.sqlite.driver import initialize_schema as initialize_sqlite_schema
from src.storage.sqlite.outbox import SqliteArchitectureDecisionOutboxStore
from tests.unit.storage._fixtures import make_architecture_decision


@pytest_asyncio.fixture(params=("sqlite", "postgres"))
async def outbox_store(request: pytest.FixtureRequest, tmp_path: Path) -> AsyncIterator[tuple[object, object]]:
    """Yield an outbox store and its transaction connection."""
    backend = str(request.param)
    if backend == "sqlite":
        connection = open_connection(":memory:")
        await initialize_sqlite_schema(connection)
        try:
            yield SqliteArchitectureDecisionOutboxStore(connection), connection
        finally:
            await close_connection(connection)
        return

    dsn = os.getenv("VAOS_TEST_POSTGRES_DSN")
    if not dsn:
        pytest.skip("VAOS_TEST_POSTGRES_DSN is not configured")
    asyncpg = pytest.importorskip("asyncpg")
    from src.storage.postgres.driver import initialize_schema
    from src.storage.postgres.outbox import PostgresArchitectureDecisionOutboxStore

    pool = await asyncpg.create_pool(dsn, min_size=1, max_size=2)
    try:
        await initialize_schema(pool)
        async with pool.acquire() as connection:
            transaction = connection.transaction()
            await transaction.start()
            try:
                # Keep the shared test database unchanged and isolate this contract
                # from outbox rows left by earlier test runs.
                await connection.execute("DELETE FROM architecture_decision_outbox")
                yield PostgresArchitectureDecisionOutboxStore(connection), connection
            finally:
                await transaction.rollback()
    finally:
        await pool.close()


async def _enqueue(store: object, connection: object, event: ArchitectureDecisionOutboxEvent, created_at: datetime, backend: str) -> None:
    if backend == "sqlite":
        connection.connection.execute("BEGIN IMMEDIATE")
        store.enqueue_in_transaction(event, created_at=created_at)
        connection.connection.commit()
        return
    async with connection.transaction():
        await store.enqueue_in_transaction(connection, event, created_at=created_at)


@pytest.mark.asyncio
async def test_outbox_claim_lease_retry_processing_and_dead_letter(
    outbox_store: tuple[object, object],
    request: pytest.FixtureRequest,
) -> None:
    store, connection = outbox_store
    backend = str(request.node.callspec.params["outbox_store"])
    now = datetime.now(UTC)
    first_decision = make_architecture_decision(id=uuid4())
    first_event = ArchitectureDecisionOutboxEvent.accepted(
        first_decision, expected_package_path=("src", "domain")
    )
    await _enqueue(store, connection, first_event, now, backend)

    assert await store.counts() == {"pending": 1}
    claimed = await store.claim_due(
        now=now + timedelta(seconds=1),
        lease_until=now + timedelta(seconds=30),
        limit=10,
    )
    assert [event.id for event in claimed] == [first_event.id]
    assert claimed[0].attempts == 1
    assert await store.claim_due(
        now=now + timedelta(seconds=2),
        lease_until=now + timedelta(seconds=40),
        limit=10,
    ) == []

    retry_at = now + timedelta(seconds=60)
    await store.mark_failed(
        first_event.id,
        error="temporary projection failure",
        available_at=retry_at,
        max_attempts=3,
    )
    assert await store.counts() == {"pending": 1}

    retried = await store.claim_due(
        now=retry_at + timedelta(seconds=1),
        lease_until=retry_at + timedelta(seconds=30),
        limit=10,
    )
    assert [event.id for event in retried] == [first_event.id]
    assert retried[0].attempts == 2
    await store.mark_processed(first_event.id, processed_at=retry_at + timedelta(seconds=2))
    assert await store.counts() == {"processed": 1}

    second_decision = make_architecture_decision(id=uuid4())
    dead_event = ArchitectureDecisionOutboxEvent.accepted(
        second_decision, expected_package_path=("src", "domain")
    )
    await _enqueue(store, connection, dead_event, retry_at, backend)
    dead_claim = await store.claim_due(
        now=retry_at + timedelta(seconds=1),
        lease_until=retry_at + timedelta(seconds=30),
        limit=10,
    )
    assert [event.id for event in dead_claim] == [dead_event.id]
    await store.mark_failed(
        dead_event.id,
        error="permanent projection failure",
        available_at=retry_at + timedelta(seconds=40),
        max_attempts=1,
    )
    assert await store.counts() == {"dead": 1, "processed": 1}
