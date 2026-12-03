"""Shared compare-and-swap contracts for architecture-decision stores."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from pathlib import Path
from uuid import uuid4

import pytest
import pytest_asyncio
from src.domain.interfaces import ArchitectureDecisionStore
from src.storage.base import StorageIntegrityError
from src.storage.filesystem.driver import FilesystemArchitectureDecisionStore
from src.storage.sqlite.driver import (
    SqliteArchitectureDecisionStore,
    close_connection,
    open_connection,
)
from src.storage.sqlite.driver import (
    initialize_schema as initialize_sqlite_schema,
)
from tests.unit.storage._fixtures import make_architecture_decision


@pytest_asyncio.fixture(params=("filesystem", "sqlite", "postgres"))
async def decision_store(request: pytest.FixtureRequest, tmp_path: Path) -> AsyncIterator[ArchitectureDecisionStore]:
    """Yield the architecture-decision port for each available backend."""
    backend = str(request.param)
    if backend == "filesystem":
        yield FilesystemArchitectureDecisionStore(tmp_path)
        return
    if backend == "sqlite":
        connection = open_connection(":memory:")
        await initialize_sqlite_schema(connection)
        try:
            yield SqliteArchitectureDecisionStore(connection)
        finally:
            await close_connection(connection)
        return

    dsn = os.getenv("VAOS_TEST_POSTGRES_DSN")
    if not dsn:
        pytest.skip("VAOS_TEST_POSTGRES_DSN is not configured")
    asyncpg = pytest.importorskip("asyncpg")
    from src.storage.postgres.driver import PostgresArchitectureDecisionStore, initialize_schema

    pool = await asyncpg.create_pool(dsn, min_size=1, max_size=2)
    try:
        await initialize_schema(pool)
        async with pool.acquire() as connection:
            yield PostgresArchitectureDecisionStore(connection)
    finally:
        await pool.close()


@pytest.mark.asyncio
async def test_decision_round_trip_duplicate_and_repository_filter(decision_store: ArchitectureDecisionStore) -> None:
    store = decision_store
    repository_id = uuid4()
    decision = make_architecture_decision(id=uuid4(), repository_id=repository_id)
    unrelated = make_architecture_decision(id=uuid4(), repository_id=uuid4())
    await store.add(decision)
    await store.add(unrelated)

    assert await store.get(decision.id) == decision
    assert {item.id for item in await store.list_by_repository(repository_id)} == {decision.id}
    with pytest.raises(StorageIntegrityError):
        await store.add(decision)


@pytest.mark.asyncio
async def test_compare_and_swap_accepts_current_version_and_rejects_stale_version(
    decision_store: ArchitectureDecisionStore,
) -> None:
    store = decision_store
    decision = make_architecture_decision(id=uuid4())
    await store.add(decision)
    stale = await store.get(decision.id)
    current = await store.get(decision.id)
    assert stale is not None and current is not None

    current.accept(actor="reviewer", rationale="Approved", reference="ADR-CONTRACT-1")
    assert await store.compare_and_swap(current, expected_version=1)
    assert not await store.compare_and_swap(stale, expected_version=1)
    saved = await store.get(decision.id)
    assert saved is not None
    assert saved.status.value == "accepted"
    assert saved.version == 2


@pytest.mark.asyncio
async def test_replace_accepted_is_atomic_and_links_both_decisions(
    decision_store: ArchitectureDecisionStore,
) -> None:
    store = decision_store
    previous = make_architecture_decision(id=uuid4())
    await store.add(previous)
    previous = await store.get(previous.id)
    assert previous is not None
    previous.accept(actor="reviewer", rationale="Approved", reference="ADR-CONTRACT-2")
    assert await store.compare_and_swap(previous, expected_version=1)

    previous = await store.get(previous.id)
    assert previous is not None
    replacement = make_architecture_decision(
        id=uuid4(), repository_id=previous.repository_id, supersedes_id=previous.id
    )
    replacement.accept(actor="reviewer", rationale="Improved", reference="ADR-CONTRACT-3")
    previous.supersede(
        replacement_id=replacement.id,
        actor="reviewer",
        reason="New constraints",
        reference="ADR-CONTRACT-3",
    )

    assert await store.replace_accepted(
        previous.id,
        expected_version=2,
        previous=previous,
        replacement=replacement,
    )
    saved_previous = await store.get(previous.id)
    saved_replacement = await store.get(replacement.id)
    assert saved_previous is not None and saved_previous.status.value == "superseded"
    assert saved_replacement is not None and saved_replacement.status.value == "accepted"
    assert saved_previous.superseded_by_id == saved_replacement.id
    assert saved_replacement.supersedes_id == saved_previous.id


@pytest.mark.asyncio
async def test_replace_accepted_conflict_leaves_both_records_unchanged(
    decision_store: ArchitectureDecisionStore,
) -> None:
    store = decision_store
    previous = make_architecture_decision(id=uuid4())
    await store.add(previous)
    previous = await store.get(previous.id)
    assert previous is not None
    previous.accept(actor="reviewer", rationale="Approved", reference="ADR-CONTRACT-4")
    assert await store.compare_and_swap(previous, expected_version=1)

    duplicate = make_architecture_decision(id=uuid4(), repository_id=previous.repository_id)
    await store.add(duplicate)
    stale_previous = await store.get(previous.id)
    candidate = await store.get(duplicate.id)
    assert stale_previous is not None and candidate is not None
    stale_previous.supersede(
        replacement_id=candidate.id,
        actor="reviewer",
        reason="Replacement attempt",
        reference="ADR-CONTRACT-5",
    )
    candidate.accept(actor="reviewer", rationale="New", reference="ADR-CONTRACT-5")

    assert not await store.replace_accepted(
        previous.id,
        expected_version=1,
        previous=stale_previous,
        replacement=candidate,
    )
    saved_previous = await store.get(previous.id)
    saved_candidate = await store.get(duplicate.id)
    assert saved_previous is not None and saved_previous.status.value == "accepted"
    assert saved_candidate is not None and saved_candidate.status.value == "proposed"
