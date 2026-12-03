"""Shared behavioral contracts for entity storage adapters.

These contracts run against filesystem, SQLite, and disposable PostgreSQL storage.
PostgreSQL is enabled only when VAOS_TEST_POSTGRES_DSN is explicitly supplied.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

import pytest
import pytest_asyncio
from src.domain.interfaces import (
    AnalysisArtifactStore,
    AnalysisRunRepository,
    FindingRepository,
    SourceFileRepository,
)
from src.storage.base import EntityNotFoundError, StorageIntegrityError
from src.storage.filesystem.driver import (
    FilesystemAnalysisArtifactStore,
    FilesystemAnalysisRunRepository,
    FilesystemFindingRepository,
    FilesystemSourceFileRepository,
)
from src.storage.sqlite.driver import (
    SqliteAnalysisArtifactStore,
    SqliteAnalysisRunRepository,
    SqliteFindingRepository,
    SqliteSourceFileRepository,
    close_connection,
    open_connection,
)
from src.storage.sqlite.driver import (
    initialize_schema as initialize_sqlite_schema,
)
from tests.unit.storage._fixtures import (
    make_analysis_artifact,
    make_analysis_run,
    make_finding,
    make_source_file,
)


@dataclass(frozen=True)
class StorageBundle:
    source_files: SourceFileRepository
    analysis_runs: AnalysisRunRepository
    findings: FindingRepository
    artifacts: AnalysisArtifactStore


@pytest_asyncio.fixture(params=("filesystem", "sqlite", "postgres"))
async def storage_bundle(request: pytest.FixtureRequest, tmp_path: Path) -> AsyncIterator[StorageBundle]:
    """Yield all four storage ports for one backend."""
    backend = str(request.param)
    if backend == "filesystem":
        yield StorageBundle(
            FilesystemSourceFileRepository(tmp_path),
            FilesystemAnalysisRunRepository(tmp_path),
            FilesystemFindingRepository(tmp_path),
            FilesystemAnalysisArtifactStore(tmp_path),
        )
        return

    if backend == "sqlite":
        connection = open_connection(":memory:")
        await initialize_sqlite_schema(connection)
        try:
            yield StorageBundle(
                SqliteSourceFileRepository(connection),
                SqliteAnalysisRunRepository(connection),
                SqliteFindingRepository(connection),
                SqliteAnalysisArtifactStore(connection),
            )
        finally:
            await close_connection(connection)
        return

    dsn = os.getenv("VAOS_TEST_POSTGRES_DSN")
    if not dsn:
        pytest.skip("VAOS_TEST_POSTGRES_DSN is not configured")
    asyncpg = pytest.importorskip("asyncpg")
    from src.storage.postgres.driver import (
        PostgresAnalysisArtifactStore,
        PostgresAnalysisRunRepository,
        PostgresFindingRepository,
        PostgresSourceFileRepository,
        initialize_schema,
    )

    pool = await asyncpg.create_pool(dsn, min_size=1, max_size=2)
    try:
        await initialize_schema(pool)
        async with pool.acquire() as connection:
            yield StorageBundle(
                PostgresSourceFileRepository(connection),
                PostgresAnalysisRunRepository(connection),
                PostgresFindingRepository(connection),
                PostgresAnalysisArtifactStore(connection),
            )
    finally:
        await pool.close()


@pytest.mark.asyncio
async def test_source_file_round_trip_filter_update_and_delete(storage_bundle: StorageBundle) -> None:
    store = storage_bundle.source_files
    repository_id = uuid4()
    entity = make_source_file(id=uuid4(), repository_id=repository_id)
    unrelated = make_source_file(id=uuid4(), repository_id=uuid4())
    await store.add(entity)
    await store.add(unrelated)
    assert await store.get(entity.id) == entity
    assert {item.id for item in await store.list_by_repository(repository_id)} == {entity.id}
    entity.relative_path = "src/updated.py"
    await store.update(entity)
    assert await store.get(entity.id) == entity
    assert {item.id for item in await store.list()} >= {entity.id, unrelated.id}
    await store.delete(entity.id)
    assert await store.get(entity.id) is None
    await store.delete(entity.id)


@pytest.mark.asyncio
async def test_source_file_rejects_duplicate_and_unknown_update(storage_bundle: StorageBundle) -> None:
    store = storage_bundle.source_files
    entity = make_source_file(id=uuid4())
    await store.add(entity)
    with pytest.raises(StorageIntegrityError):
        await store.add(entity)
    with pytest.raises(EntityNotFoundError):
        await store.update(make_source_file(id=uuid4()))


@pytest.mark.asyncio
async def test_analysis_run_round_trip_filter_update_and_delete(storage_bundle: StorageBundle) -> None:
    store = storage_bundle.analysis_runs
    repository_id = uuid4()
    entity = make_analysis_run(id=uuid4(), repository_id=repository_id)
    unrelated = make_analysis_run(id=uuid4(), repository_id=uuid4())
    await store.add(entity)
    await store.add(unrelated)
    assert await store.get(entity.id) == entity
    assert {item.id for item in await store.list_by_repository(repository_id)} == {entity.id}
    entity.attempt_number = 2
    await store.update(entity)
    assert await store.get(entity.id) == entity
    assert {item.id for item in await store.list()} >= {entity.id, unrelated.id}
    await store.delete(entity.id)
    assert await store.get(entity.id) is None
    await store.delete(entity.id)


@pytest.mark.asyncio
async def test_analysis_run_rejects_duplicate_and_unknown_update(storage_bundle: StorageBundle) -> None:
    store = storage_bundle.analysis_runs
    entity = make_analysis_run(id=uuid4())
    await store.add(entity)
    with pytest.raises(StorageIntegrityError):
        await store.add(entity)
    with pytest.raises(EntityNotFoundError):
        await store.update(make_analysis_run(id=uuid4()))


@pytest.mark.asyncio
async def test_finding_round_trip_filter_update_and_delete(storage_bundle: StorageBundle) -> None:
    store = storage_bundle.findings
    run_id = uuid4()
    entity = make_finding(id=uuid4(), analysis_run_id=run_id)
    unrelated = make_finding(id=uuid4(), analysis_run_id=uuid4())
    await store.add(entity)
    await store.add(unrelated)
    assert await store.get(entity.id) == entity
    assert {item.id for item in await store.list_by_analysis_run(run_id)} == {entity.id}
    entity.message = "Updated finding message"
    await store.update(entity)
    assert await store.get(entity.id) == entity
    assert {item.id for item in await store.list()} >= {entity.id, unrelated.id}
    await store.delete(entity.id)
    assert await store.get(entity.id) is None
    await store.delete(entity.id)


@pytest.mark.asyncio
async def test_finding_rejects_duplicate_and_unknown_update(storage_bundle: StorageBundle) -> None:
    store = storage_bundle.findings
    entity = make_finding(id=uuid4())
    await store.add(entity)
    with pytest.raises(StorageIntegrityError):
        await store.add(entity)
    with pytest.raises(EntityNotFoundError):
        await store.update(make_finding(id=uuid4()))


@pytest.mark.asyncio
async def test_analysis_artifact_round_trip_filters_update_and_delete(storage_bundle: StorageBundle) -> None:
    store = storage_bundle.artifacts
    repository_id = uuid4()
    run_id = uuid4()
    entity = make_analysis_artifact(id=uuid4(), repository_id=repository_id, analysis_run_id=run_id)
    other_type = make_analysis_artifact(
        id=uuid4(),
        repository_id=repository_id,
        analysis_run_id=run_id,
        artifact_type="different_type",
    )
    unrelated = make_analysis_artifact(id=uuid4(), repository_id=uuid4(), analysis_run_id=uuid4())
    await store.add(entity)
    await store.add(other_type)
    await store.add(unrelated)
    assert await store.get(entity.id) == entity
    assert {item.id for item in await store.list_by_analysis_run(run_id)} == {entity.id, other_type.id}
    assert {item.id for item in await store.list_by_repository(repository_id)} == {entity.id, other_type.id}
    assert {item.id for item in await store.list_by_type(run_id, entity.artifact_type)} == {entity.id}
    entity.payload = {"nodes": [{"id": "updated"}], "count": 1}
    await store.update(entity)
    assert await store.get(entity.id) == entity
    assert {item.id for item in await store.list()} >= {entity.id, unrelated.id}
    await store.delete(entity.id)
    assert await store.get(entity.id) is None
    await store.delete(entity.id)


@pytest.mark.asyncio
async def test_analysis_artifact_rejects_duplicate_and_unknown_update(storage_bundle: StorageBundle) -> None:
    store = storage_bundle.artifacts
    entity = make_analysis_artifact(id=uuid4())
    await store.add(entity)
    with pytest.raises(StorageIntegrityError):
        await store.add(entity)
    with pytest.raises(EntityNotFoundError):
        await store.update(make_analysis_artifact(id=uuid4()))
