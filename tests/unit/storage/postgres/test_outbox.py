from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from src.domain.architecture_decision_outbox import ArchitectureDecisionOutboxEvent
from src.storage.base import StorageConnectionError
from src.storage.postgres.driver import PostgresArchitectureDecisionStore
from src.storage.postgres.outbox import PostgresArchitectureDecisionOutboxStore

from tests.unit.storage._fixtures import make_architecture_decision
from tests.unit.storage.postgres.test_driver import FakeAsyncpgConnection


class OutboxConnection(FakeAsyncpgConnection):
    def __init__(self) -> None:
        super().__init__()
        self.tables["architecture_decision_outbox"] = {}
        self.fail_outbox_insert = False
        self.claim_sql = ""

    async def execute(self, query: str, *args: Any, timeout: float | None = None) -> str:
        if query.startswith("UPDATE architecture_decisions SET repository_id="):
            row_id = args[-2]
            expected_version = args[-1]
            row = self.tables["architecture_decisions"].get(row_id)
            if row is None or row["version"] != expected_version:
                return "UPDATE 0"
            row.update(
                dict(
                    zip(
                        (
                            "repository_id",
                            "status",
                            "version",
                            "payload",
                            "created_at",
                            "updated_at",
                        ),
                        args[:-2],
                        strict=True,
                    )
                )
            )
            return "UPDATE 1"
        if "INSERT INTO architecture_decision_outbox" in query:
            if self.fail_outbox_insert:
                raise __import__("asyncpg").PostgresError("simulated outbox insert failure")
            row_id, event_type, aggregate_id, payload, available_at, created_at = args
            if row_id in self.tables["architecture_decision_outbox"]:
                raise __import__("asyncpg").UniqueViolationError("duplicate outbox id")
            self.tables["architecture_decision_outbox"][row_id] = {
                "id": row_id,
                "event_type": event_type,
                "aggregate_id": aggregate_id,
                "payload": payload,
                "status": "pending",
                "attempts": 0,
                "available_at": available_at,
                "locked_until": None,
                "processed_at": None,
                "last_error": None,
                "created_at": created_at,
            }
            return "INSERT 0 1"
        if query.startswith("UPDATE architecture_decision_outbox SET status=CASE"):
            max_attempts, available_at, error, row_id = args
            row = self.tables["architecture_decision_outbox"][row_id]
            row.update(
                status="dead" if row["attempts"] >= max_attempts else "pending",
                available_at=available_at,
                locked_until=None,
                last_error=error,
            )
            return "UPDATE 1"
        return await super().execute(query, *args, timeout=timeout)

    async def fetch(self, query: str, *args: Any, timeout: float | None = None) -> list[Any]:
        if query.startswith("WITH due AS"):
            self.claim_sql = query
            now, limit, lease_until = args
            rows = sorted(
                self.tables["architecture_decision_outbox"].values(),
                key=lambda r: (r["created_at"], r["id"]),
            )
            claimed = []
            for row in rows:
                if len(claimed) >= limit:
                    break
                if row["status"] != "pending" or row["available_at"] > now:
                    continue
                if row["locked_until"] is not None and row["locked_until"] > now:
                    continue
                row["attempts"] += 1
                row["locked_until"] = lease_until
                claimed.append(dict(row))
            return claimed
        if query.startswith("SELECT status,COUNT(*)"):
            counts: dict[str, int] = {}
            for row in self.tables["architecture_decision_outbox"].values():
                counts[row["status"]] = counts.get(row["status"], 0) + 1
            return [{"status": key, "amount": value} for key, value in counts.items()]
        return await super().fetch(query, *args, timeout=timeout)


@pytest.fixture
def pg_conn() -> OutboxConnection:
    return OutboxConnection()


def make_event() -> ArchitectureDecisionOutboxEvent:
    decision = make_architecture_decision()
    return ArchitectureDecisionOutboxEvent.accepted(decision, expected_package_path=("src",))


@pytest.mark.asyncio
async def test_decision_and_outbox_insert_roll_back_as_one_transaction(
    pg_conn: OutboxConnection,
) -> None:
    store = PostgresArchitectureDecisionStore(pg_conn)
    decision = make_architecture_decision()
    await store.add(decision)
    decision.accept(actor="reviewer", rationale="Approved", reference="ADR-20")
    event = make_event()

    pg_conn.fail_outbox_insert = True
    with pytest.raises(StorageConnectionError, match="decision/outbox transaction failed"):
        await store.compare_and_swap_with_outbox(decision, expected_version=1, event=event)

    persisted = await store.get(decision.id)
    assert persisted is not None
    assert persisted.status.value == "proposed"
    assert persisted.version == 1
    assert pg_conn.tables["architecture_decision_outbox"] == {}


@pytest.mark.asyncio
async def test_outbox_claim_sets_lease_and_prevents_second_worker_claim(
    pg_conn: OutboxConnection,
) -> None:
    store = PostgresArchitectureDecisionOutboxStore(pg_conn)
    now = datetime.now(UTC)
    event = make_event()
    await store.enqueue_in_transaction(pg_conn, event, created_at=now)

    first = await store.claim_due(now=now, lease_until=now + timedelta(seconds=30), limit=10)
    second = await store.claim_due(
        now=now + timedelta(seconds=1), lease_until=now + timedelta(seconds=31), limit=10
    )

    assert [item.id for item in first] == [event.id]
    assert second == []
    assert "FOR UPDATE SKIP LOCKED" in pg_conn.claim_sql
    assert "locked_until<=$1" in pg_conn.claim_sql


@pytest.mark.asyncio
async def test_outbox_reclaims_expired_lease_and_preserves_retry_metadata(
    pg_conn: OutboxConnection,
) -> None:
    store = PostgresArchitectureDecisionOutboxStore(pg_conn)
    now = datetime.now(UTC)
    event = make_event()
    await store.enqueue_in_transaction(pg_conn, event, created_at=now)

    first = await store.claim_due(now=now, lease_until=now + timedelta(seconds=5), limit=1)
    recovered = await store.claim_due(
        now=now + timedelta(seconds=6), lease_until=now + timedelta(seconds=20), limit=1
    )

    assert len(first) == 1
    assert len(recovered) == 1
    assert recovered[0].id == event.id
    assert recovered[0].attempts == 2


@pytest.mark.asyncio
async def test_outbox_failure_moves_to_dead_after_max_attempts(pg_conn: OutboxConnection) -> None:
    store = PostgresArchitectureDecisionOutboxStore(pg_conn)
    now = datetime.now(UTC)
    event = make_event()
    await store.enqueue_in_transaction(pg_conn, event, created_at=now)
    await store.claim_due(now=now, lease_until=now + timedelta(seconds=1), limit=1)

    await store.mark_failed(event.id, error="projection failed", available_at=now, max_attempts=1)
    row = pg_conn.tables["architecture_decision_outbox"][str(event.id)]
    assert row["status"] == "dead"
    assert row["last_error"] == "projection failed"
    assert await store.counts() == {"dead": 1}
