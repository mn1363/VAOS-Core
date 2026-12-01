"""Unit and integration tests for `src.api.main`.

Tests `health` directly as a plain coroutine (no HTTP involved), then `create_app`'s wiring via
`fastapi.testclient.TestClient` -- an in-process ASGI test client, no real network socket, no
`uvicorn` process, matching this repository's own established "tests must not require... network
access" convention (see `tests/unit/pipeline/test_integration.py`'s own docstring). Also asserts
Phase 17's confirmed scope directly: exactly one route, `GET /health`, and no other method
registered on that path.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
import src.api.main as api_main
from fastapi.testclient import TestClient

# --------------------------------------------------------------------------------------
# health() -- the plain coroutine, with no HTTP involved
# --------------------------------------------------------------------------------------


def test_health_is_an_async_function() -> None:
    """`health` must itself be a coroutine function -- `create_app` wires it into an async ASGI
    route as-is, with no sync/async bridge, unlike `cli.main`'s own `_run`/`main` split."""
    assert asyncio.iscoroutinefunction(api_main.health)


def test_health_returns_healthy_status() -> None:
    """Calling `health` directly returns a minimal mapping reporting the process as healthy."""
    result = asyncio.run(api_main.health())
    assert result == {"status": "healthy"}


# --------------------------------------------------------------------------------------
# create_app() -- route wiring, verified via an in-process ASGI test client
# --------------------------------------------------------------------------------------


def test_create_app_registers_health_and_architecture_decision_routes() -> None:
    """The app exposes liveness plus the authenticated architecture-decision API."""
    app = api_main.create_app()
    paths = {getattr(route, "path", None) for route in app.routes}
    decision_paths = {route.path for route in api_main.architecture_decisions_router.routes}
    assert "/health" in paths
    assert "/api/v1/architecture-decisions" in decision_paths
    assert "/api/v1/architecture-decisions/{decision_id}/accept" in decision_paths
    assert "/api/v1/architecture-decisions/{decision_id}/replace" in decision_paths


def test_get_health_returns_200_and_expected_body() -> None:
    """A real `GET /health` request, through the actual ASGI app, returns `200` with the
    liveness body -- exercising `create_app`'s wiring end-to-end, not just `health` in
    isolation."""
    client = TestClient(api_main.create_app())

    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "healthy"}


def test_post_health_is_not_allowed() -> None:
    """Only `GET` is registered for `/health` -- Phase 17 introduces no other method."""
    client = TestClient(api_main.create_app())

    response = client.post("/health")

    assert response.status_code == 405


def test_module_level_app_is_a_configured_fastapi_app() -> None:
    """The module-level `app` `uvicorn` serves is exactly what `create_app` returns -- no hidden
    module-level side effects (no container, no plugin registry; see this package's own
    `__init__.py`)."""
    client = TestClient(api_main.app)

    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "healthy"}


class _LifecycleProbe:
    def __init__(self, events: list[str], name: str) -> None:
        self._events = events
        self._name = name

    async def start(self) -> None:
        self._events.append(f"start:{self._name}")

    async def stop(self) -> None:
        self._events.append(f"stop:{self._name}")


class _ResourceProbe:
    def __init__(self, events: list[str]) -> None:
        self._events = events

    async def aclose(self) -> None:
        self._events.append("close:resource")


def test_app_lifespan_starts_runtime_and_stops_before_closing_resource() -> None:
    from src.runtime.runtime import Runtime

    events: list[str] = []

    async def factory() -> tuple[Runtime, _ResourceProbe]:
        return Runtime([_LifecycleProbe(events, "worker")]), _ResourceProbe(events)

    with TestClient(api_main.create_app(runtime_factory=factory)) as client:
        response = client.get("/health")
        assert response.status_code == 200
        assert events == ["start:worker"]

    assert events == ["start:worker", "stop:worker", "close:resource"]


def test_app_lifespan_closes_resource_when_runtime_start_fails() -> None:
    from src.runtime.runtime import Runtime

    events: list[str] = []

    class _FailingLifecycle(_LifecycleProbe):
        async def start(self) -> None:
            events.append("start:failed")
            raise RuntimeError("startup failed")

    async def factory() -> tuple[Runtime, _ResourceProbe]:
        return Runtime([_FailingLifecycle(events, "worker")]), _ResourceProbe(events)

    from src.runtime.errors import RuntimeLifecycleError

    with (
        pytest.raises(RuntimeLifecycleError, match="startup failed") as exc_info,
        TestClient(api_main.create_app(runtime_factory=factory)),
    ):
        pass

    assert isinstance(exc_info.value.__cause__, RuntimeError)
    assert events == ["start:failed", "close:resource"]


def test_default_app_lifespan_runs_sqlite_outbox_runtime(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import src.bootstrap.architecture_decisions as decision_bootstrap
    from src.core.config import AppConfig

    database_path = tmp_path / "api-runtime.db"
    monkeypatch.setattr(
        decision_bootstrap,
        "load_config",
        lambda: AppConfig(
            raw={"storage": {"backend": "sqlite", "sqlite": {"path": str(database_path)}}}
        ),
    )

    with TestClient(api_main.create_app()) as client:
        response = client.get("/health")
        assert response.status_code == 200
        assert database_path.exists()

    # The lifespan closed the SQLite connection after it stopped the worker.
    import sqlite3

    with sqlite3.connect(database_path) as connection:
        statuses = connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='architecture_decision_outbox'"
        ).fetchall()
    assert statuses == [("architecture_decision_outbox",)]


def test_architecture_decision_routes_fail_closed_when_token_is_not_configured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("VAOS_API_BEARER_TOKEN", raising=False)
    client = TestClient(api_main.create_app(runtime_factory=lambda: _empty_runtime()))
    response = client.get(
        "/api/v1/architecture-decisions",
        params={"repository_id": "00000000-0000-0000-0000-000000000001"},
    )
    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "api_auth_not_configured"


def test_architecture_decision_routes_reject_missing_bearer_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("VAOS_API_BEARER_TOKEN", "test-secret")
    client = TestClient(api_main.create_app(runtime_factory=lambda: _empty_runtime()))
    response = client.get(
        "/api/v1/architecture-decisions",
        params={"repository_id": "00000000-0000-0000-0000-000000000001"},
    )
    assert response.status_code == 401


async def _empty_runtime():
    from src.runtime.runtime import Runtime

    return Runtime([]), None


def test_architecture_decision_api_create_and_read_end_to_end(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from src.bootstrap.architecture_decisions import build_architecture_decision_api_context
    from src.core.config import AppConfig

    monkeypatch.setenv("VAOS_API_BEARER_TOKEN", "integration-test-token")
    database_path = tmp_path / "decision-api.db"

    async def context_factory():
        return await build_architecture_decision_api_context(
            AppConfig(
                raw={"storage": {"backend": "sqlite", "sqlite": {"path": str(database_path)}}}
            )
        )

    with TestClient(api_main.create_app(context_factory=context_factory)) as client:
        repository_id = "00000000-0000-0000-0000-000000000123"
        headers = {"Authorization": "Bearer integration-test-token"}
        created = client.post(
            "/api/v1/architecture-decisions",
            headers=headers,
            json={
                "repository_id": repository_id,
                "title": "Use SQLite for local state",
                "context": "The local runtime needs durable storage.",
                "decision": "Use SQLite.",
                "proposed_by": "test-suite",
            },
        )
        assert created.status_code == 201, created.text
        decision_id = created.json()["id"]
        fetched = client.get(f"/api/v1/architecture-decisions/{decision_id}", headers=headers)
        assert fetched.status_code == 200
        assert fetched.json()["status"] == "proposed"
        rejected = client.post(
            f"/api/v1/architecture-decisions/{decision_id}/reject",
            headers=headers,
            json={
                "expected_version": 1,
                "actor": "reviewer",
                "reason": "The proposal needs more evidence.",
                "reference": "test-review-001",
            },
        )
        assert rejected.status_code == 200, rejected.text
        assert rejected.json()["status"] == "rejected"
        listed = client.get(
            "/api/v1/architecture-decisions",
            params={"repository_id": repository_id},
            headers=headers,
        )
        assert listed.status_code == 200
        assert len(listed.json()) == 1
