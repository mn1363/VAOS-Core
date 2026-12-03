"""Shared behavioral contract for source-repository storage adapters.

The same tests run against filesystem, SQLite, and a disposable live PostgreSQL database.
PostgreSQL is enabled only when VAOS_TEST_POSTGRES_DSN is explicitly supplied.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from pathlib import Path
from uuid import uuid4

import pytest
import pytest_asyncio
from src.domain.entities import RepositoryProvider, RepositoryStatus
from src.domain.interfaces import SourceRepositoryStore
from src.storage.base import EntityNotFoundError, StorageIntegrityError
from src.storage.filesystem.driver import FilesystemSourceRepositoryStore
from src.storage.sqlite.driver import SqliteSourceRepositoryStore, close_connection, open_connection
from src.storage.sqlite.driver import initialize_schema as initialize_sqlite_schema
from tests.unit.storage._fixtures import make_source_repository


@pytest_asyncio.fixture(params=("filesystem", "sqlite", "postgres"))
async def repository_store(request: pytest.FixtureRequest, tmp_path: Path) -> AsyncIterator[SourceRepositoryStore]:
    """Yield the same repository port backed by each configured storage engine."""
    backend = str(request.param)
    if backend == "filesystem":
        yield FilesystemSourceRepositoryStore(tmp_path)
        return
    if backend == "sqlite":
        connection = open_connection(":memory:")
        await initialize_sqlite_schema(connection)
        try:
            yield SqliteSourceRepositoryStore(connection)
        finally:
            await close_connection(connection)
        return

    dsn = os.getenv("VAOS_TEST_POSTGRES_DSN")
    if not dsn:
        pytest.skip("VAOS_TEST_POSTGRES_DSN is not configured")
    asyncpg = pytest.importorskip("asyncpg")
    from src.storage.postgres.driver import PostgresSourceRepositoryStore, initialize_schema

    pool = await asyncpg.create_pool(dsn, min_size=1, max_size=2)
    try:
        await initialize_schema(pool)
        async with pool.acquire() as connection:
            yield PostgresSourceRepositoryStore(connection)
    finally:
        await pool.close()


@pytest.mark.asyncio
async def test_round_trip_preserves_domain_fields(repository_store: SourceRepositoryStore) -> None:
    store = repository_store
    entity = make_source_repository(id=uuid4(), source_uri=f"https://example.test/{uuid4()}")

    await store.add(entity)
    actual = await store.get(entity.id)

    assert actual is not None
    assert actual.id == entity.id
    assert actual.name == entity.name
    assert actual.source_uri == entity.source_uri
    assert actual.provider is RepositoryProvider.GITHUB
    assert actual.default_branch == entity.default_branch
    assert actual.status is RepositoryStatus.COLLECTING
    assert actual.metadata == entity.metadata
    assert actual.created_at == entity.created_at
    assert actual.updated_at == entity.updated_at


@pytest.mark.asyncio
async def test_duplicate_id_is_rejected(repository_store: SourceRepositoryStore) -> None:
    store = repository_store
    entity = make_source_repository(id=uuid4(), source_uri=f"https://example.test/{uuid4()}")
    await store.add(entity)

    with pytest.raises(StorageIntegrityError):
        await store.add(entity)


@pytest.mark.asyncio
async def test_duplicate_source_uri_is_rejected(repository_store: SourceRepositoryStore) -> None:
    store = repository_store
    source_uri = f"https://example.test/{uuid4()}"
    await store.add(make_source_repository(id=uuid4(), source_uri=source_uri))

    with pytest.raises(StorageIntegrityError):
        await store.add(make_source_repository(id=uuid4(), source_uri=source_uri))


@pytest.mark.asyncio
async def test_update_and_delete_have_consistent_semantics(repository_store: SourceRepositoryStore) -> None:
    store = repository_store
    entity = make_source_repository(id=uuid4(), source_uri=f"https://example.test/{uuid4()}")
    await store.add(entity)
    entity.name = "updated-name"
    await store.update(entity)

    actual = await store.get(entity.id)
    assert actual is not None and actual.name == "updated-name"
    await store.delete(entity.id)
    assert await store.get(entity.id) is None
    await store.delete(entity.id)  # deleting an absent record is idempotent


@pytest.mark.asyncio
async def test_update_unknown_id_raises_not_found(repository_store: SourceRepositoryStore) -> None:
    store = repository_store
    entity = make_source_repository(id=uuid4(), source_uri=f"https://example.test/{uuid4()}")

    with pytest.raises(EntityNotFoundError):
        await store.update(entity)


@pytest.mark.asyncio
async def test_list_and_source_uri_lookup_are_consistent(repository_store: SourceRepositoryStore) -> None:
    store = repository_store
    first = make_source_repository(id=uuid4(), source_uri=f"https://example.test/{uuid4()}")
    second = make_source_repository(id=uuid4(), source_uri=f"https://example.test/{uuid4()}")
    await store.add(first)
    await store.add(second)

    listed = await store.list()
    assert {item.id for item in listed} >= {first.id, second.id}
    found = await store.get_by_source_uri(first.source_uri)
    assert found is not None and found.id == first.id


@pytest.mark.asyncio
async def test_update_cannot_claim_another_repository_source_uri(repository_store: SourceRepositoryStore) -> None:
    store = repository_store
    source_uri = f"https://example.test/{uuid4()}"
    first = make_source_repository(id=uuid4(), source_uri=source_uri)
    second = make_source_repository(id=uuid4(), source_uri=f"https://example.test/{uuid4()}")
    await store.add(first)
    await store.add(second)
    second.source_uri = source_uri

    with pytest.raises(StorageIntegrityError):
        await store.update(second)

    persisted = await store.get(second.id)
    assert persisted is not None
    assert persisted.source_uri != source_uri
