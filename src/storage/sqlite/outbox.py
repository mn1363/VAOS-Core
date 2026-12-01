from __future__ import annotations

import asyncio
import json
import sqlite3
from datetime import datetime
from typing import Any
from uuid import UUID

from src.domain.architecture_decision_outbox import ArchitectureDecisionOutboxEvent
from src.storage.base import StorageConnectionError

from .driver import SqliteConnection


class SqliteArchitectureDecisionOutboxStore:
    def __init__(self, connection: SqliteConnection) -> None:
        self._connection = connection

    def enqueue_in_transaction(
        self, event: ArchitectureDecisionOutboxEvent, *, created_at: datetime
    ) -> None:
        self._connection.connection.execute(
            "INSERT INTO architecture_decision_outbox (id,event_type,aggregate_id,payload,status,attempts,available_at,created_at) "
            "VALUES (?,?,?,?, 'pending',0,?,?)",
            (
                str(event.id),
                event.event_type,
                str(event.aggregate_id),
                json.dumps(event.payload, allow_nan=False),
                (event.available_at or created_at).isoformat(),
                created_at.isoformat(),
            ),
        )

    async def claim_due(
        self, *, now: datetime, lease_until: datetime, limit: int
    ) -> list[ArchitectureDecisionOutboxEvent]:
        def claim() -> list[dict[str, Any]]:
            conn = self._connection.connection
            conn.execute("BEGIN IMMEDIATE")
            try:
                rows = conn.execute(
                    "SELECT * FROM architecture_decision_outbox WHERE status='pending' "
                    "AND available_at<=? AND (locked_until IS NULL OR locked_until<=?) ORDER BY created_at,id LIMIT ?",
                    (now.isoformat(), now.isoformat(), limit),
                ).fetchall()
                for row in rows:
                    conn.execute(
                        "UPDATE architecture_decision_outbox SET attempts=attempts+1,locked_until=? WHERE id=?",
                        (lease_until.isoformat(), row["id"]),
                    )
                conn.commit()
                return [dict(row) for row in rows]
            except sqlite3.Error:
                conn.rollback()
                raise

        async with self._connection.lock:
            try:
                rows = await asyncio.to_thread(claim)
            except sqlite3.Error as exc:
                raise StorageConnectionError(f"could not claim outbox events: {exc}") from exc
        return [
            ArchitectureDecisionOutboxEvent(
                UUID(r["id"]),
                r["event_type"],
                UUID(r["aggregate_id"]),
                json.loads(r["payload"]),
                int(r["attempts"]) + 1,
                datetime.fromisoformat(r["available_at"]),
                datetime.fromisoformat(r["created_at"]),
                r["last_error"],
            )
            for r in rows
        ]

    async def mark_processed(self, event_id: UUID, *, processed_at: datetime) -> None:
        await self._execute(
            "UPDATE architecture_decision_outbox SET status='processed',processed_at=?,locked_until=NULL,last_error=NULL WHERE id=?",
            (processed_at.isoformat(), str(event_id)),
        )

    async def mark_failed(
        self, event_id: UUID, *, error: str, available_at: datetime, max_attempts: int
    ) -> None:
        await self._execute(
            "UPDATE architecture_decision_outbox SET status=CASE WHEN attempts>=? THEN 'dead' ELSE 'pending' END,"
            "available_at=?,locked_until=NULL,last_error=? WHERE id=?",
            (max_attempts, available_at.isoformat(), error, str(event_id)),
        )

    async def counts(self) -> dict[str, int]:
        def query() -> dict[str, int]:
            return {
                str(r["status"]): int(r["amount"])
                for r in self._connection.connection.execute(
                    "SELECT status,COUNT(*) AS amount FROM architecture_decision_outbox GROUP BY status"
                )
            }

        async with self._connection.lock:
            try:
                return await asyncio.to_thread(query)
            except sqlite3.Error as exc:
                raise StorageConnectionError(f"could not count outbox events: {exc}") from exc

    async def _execute(self, sql: str, values: tuple[Any, ...]) -> None:
        def execute() -> None:
            self._connection.connection.execute(sql, values)
            self._connection.connection.commit()

        async with self._connection.lock:
            try:
                await asyncio.to_thread(execute)
            except sqlite3.Error as exc:
                self._connection.connection.rollback()
                raise StorageConnectionError(f"could not update outbox event: {exc}") from exc
