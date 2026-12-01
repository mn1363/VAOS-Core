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


def test_create_app_registers_exactly_one_route() -> None:
    """Phase 17's confirmed scope is exactly one operation: `GET /health`, and nothing else."""
    app = api_main.create_app()
    paths = {getattr(route, "path", None) for route in app.routes}
    assert paths == {"/health"}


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
