from __future__ import annotations

import json
from datetime import datetime
from typing import Any
from uuid import UUID

import asyncpg  # type: ignore[import-untyped]

from src.domain.architecture_decision_outbox import ArchitectureDecisionOutboxEvent
from src.storage.base import StorageConnectionError


class PostgresArchitectureDecisionOutboxStore:
    def __init__(self, connection: Any) -> None:
        self._connection = connection

    async def enqueue_in_transaction(
        self, connection: Any, event: ArchitectureDecisionOutboxEvent, *, created_at: datetime
    ) -> None:
        await connection.execute(
            "INSERT INTO architecture_decision_outbox "
            "(id,event_type,aggregate_id,payload,status,attempts,available_at,created_at) "
            "VALUES ($1,$2,$3,$4,'pending',0,$5,$6)",
            str(event.id),
            event.event_type,
            str(event.aggregate_id),
            json.dumps(event.payload, allow_nan=False),
            (event.available_at or created_at).isoformat(),
            created_at.isoformat(),
        )

    async def claim_due(
        self, *, now: datetime, lease_until: datetime, limit: int
    ) -> list[ArchitectureDecisionOutboxEvent]:
        async def claim(conn: Any) -> list[dict[str, Any]]:
            rows = await conn.fetch(
                "WITH due AS (SELECT id FROM architecture_decision_outbox WHERE status='pending' "
                "AND available_at<=$1 AND (locked_until IS NULL OR locked_until<=$1) ORDER BY created_at,id "
                "FOR UPDATE SKIP LOCKED LIMIT $2) UPDATE architecture_decision_outbox o "
                "SET attempts=o.attempts+1,locked_until=$3 FROM due WHERE o.id=due.id RETURNING o.*",
                now.isoformat(),
                limit,
                lease_until.isoformat(),
            )
            return [dict(r) for r in rows]

        try:
            acquire = getattr(self._connection, "acquire", None)
            if acquire is not None:
                async with acquire() as conn, conn.transaction():
                    rows = await claim(conn)
            else:
                async with self._connection.transaction():
                    rows = await claim(self._connection)
        except asyncpg.PostgresError as exc:
            raise StorageConnectionError(f"could not claim outbox events: {exc}") from exc
        return [
            ArchitectureDecisionOutboxEvent(
                UUID(r["id"]),
                r["event_type"],
                UUID(r["aggregate_id"]),
                json.loads(r["payload"]),
                int(r["attempts"]),
                datetime.fromisoformat(r["available_at"]),
                datetime.fromisoformat(r["created_at"]),
                r["last_error"],
            )
            for r in rows
        ]

    async def mark_processed(self, event_id: UUID, *, processed_at: datetime) -> None:
        await self._execute(
            "UPDATE architecture_decision_outbox SET status='processed',processed_at=$1,locked_until=NULL,last_error=NULL WHERE id=$2",
            processed_at.isoformat(),
            str(event_id),
        )

    async def mark_failed(
        self, event_id: UUID, *, error: str, available_at: datetime, max_attempts: int
    ) -> None:
        await self._execute(
            "UPDATE architecture_decision_outbox SET status=CASE WHEN attempts>=$1 THEN 'dead' ELSE 'pending' END,"
            "available_at=$2,locked_until=NULL,last_error=$3 WHERE id=$4",
            max_attempts,
            available_at.isoformat(),
            error,
            str(event_id),
        )

    async def counts(self) -> dict[str, int]:
        try:
            rows = await self._connection.fetch(
                "SELECT status,COUNT(*) AS amount FROM architecture_decision_outbox GROUP BY status"
            )
        except asyncpg.PostgresError as exc:
            raise StorageConnectionError(f"could not count outbox events: {exc}") from exc
        return {str(r["status"]): int(r["amount"]) for r in rows}

    async def _execute(self, query: str, *args: Any) -> None:
        try:
            await self._connection.execute(query, *args)
        except asyncpg.PostgresError as exc:
            raise StorageConnectionError(f"could not update outbox event: {exc}") from exc
