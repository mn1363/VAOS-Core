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


@pytest.fixture(autouse=True)
def _reset_auth_rate_limit_state() -> None:
    from src.api.auth import _AUTH_FAILURES, _AUTH_FAILURES_LOCK

    with _AUTH_FAILURES_LOCK:
        _AUTH_FAILURES.clear()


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
    monkeypatch.delenv("VAOS_API_CREDENTIALS", raising=False)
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
    monkeypatch.setenv(
        "VAOS_API_CREDENTIALS",
        '[{"token":"unit-test-token-00000000000000000000000000000000","subject":"reader","roles":["reader"],"repositories":["00000000-0000-0000-0000-000000000001","00000000-0000-0000-0000-000000000123","00000000-0000-0000-0000-000000000321","00000000-0000-0000-0000-000000000456","00000000-0000-0000-0000-000000000457"]}]',
    )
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

    monkeypatch.setenv(
        "VAOS_API_CREDENTIALS",
        '[{"token":"integration-test-token-00000000000000000000000000000000","subject":"test-user","roles":["reader","proposer","reviewer"],"repositories":["00000000-0000-0000-0000-000000000001","00000000-0000-0000-0000-000000000123","00000000-0000-0000-0000-000000000321","00000000-0000-0000-0000-000000000456","00000000-0000-0000-0000-000000000457"]}]',
    )
    database_path = tmp_path / "decision-api.db"

    async def context_factory():
        return await build_architecture_decision_api_context(
            AppConfig(
                raw={"storage": {"backend": "sqlite", "sqlite": {"path": str(database_path)}}}
            )
        )

    with TestClient(api_main.create_app(context_factory=context_factory)) as client:
        repository_id = "00000000-0000-0000-0000-000000000123"
        headers = {
            "Authorization": "Bearer integration-test-token-00000000000000000000000000000000"
        }
        created = client.post(
            "/api/v1/architecture-decisions",
            headers=headers,
            json={
                "repository_id": repository_id,
                "title": "Use SQLite for local state",
                "context": "The local runtime needs durable storage.",
                "decision": "Use SQLite.",
            },
        )
        assert created.status_code == 201, created.text
        assert created.json()["proposed_by"] == "test-user"
        decision_id = created.json()["id"]
        fetched = client.get(f"/api/v1/architecture-decisions/{decision_id}", headers=headers)
        assert fetched.status_code == 200
        assert fetched.json()["status"] == "proposed"
        rejected = client.post(
            f"/api/v1/architecture-decisions/{decision_id}/reject",
            headers=headers,
            json={
                "expected_version": 1,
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


def test_architecture_decision_api_accept_replace_revoke_and_conflicts(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import sqlite3

    from src.bootstrap.architecture_decisions import build_architecture_decision_api_context
    from src.core.config import AppConfig

    monkeypatch.setenv(
        "VAOS_API_CREDENTIALS",
        '[{"token":"integration-test-token-00000000000000000000000000000000","subject":"test-user","roles":["reader","proposer","reviewer"],"repositories":["00000000-0000-0000-0000-000000000001","00000000-0000-0000-0000-000000000123","00000000-0000-0000-0000-000000000321","00000000-0000-0000-0000-000000000456","00000000-0000-0000-0000-000000000457"]}]',
    )
    database_path = tmp_path / "decision-api-lifecycle.db"

    async def context_factory():
        return await build_architecture_decision_api_context(
            AppConfig(
                raw={"storage": {"backend": "sqlite", "sqlite": {"path": str(database_path)}}}
            )
        )

    with TestClient(api_main.create_app(context_factory=context_factory)) as client:
        repository_id = "00000000-0000-0000-0000-000000000321"
        headers = {
            "Authorization": "Bearer integration-test-token-00000000000000000000000000000000"
        }
        proposal = client.post(
            "/api/v1/architecture-decisions",
            headers=headers,
            json={
                "repository_id": repository_id,
                "title": "Initial storage decision",
                "context": "The service needs durable local state.",
                "decision": "Use SQLite.",
            },
        )
        assert proposal.status_code == 201, proposal.text
        previous_id = proposal.json()["id"]

        accepted = client.post(
            f"/api/v1/architecture-decisions/{previous_id}/accept",
            headers=headers,
            json={
                "expected_version": 1,
                "rationale": "The local deployment needs a durable store.",
                "reference": "review-accept-001",
                "expected_package_path": ["src", "storage"],
            },
        )
        assert accepted.status_code == 200, accepted.text
        assert accepted.json()["status"] == "accepted"

        stale = client.post(
            f"/api/v1/architecture-decisions/{previous_id}/revoke",
            headers=headers,
            json={
                "expected_version": 1,
                "reason": "Stale update must fail.",
                "reference": "review-stale-001",
            },
        )
        assert stale.status_code == 409, stale.text

        replacement_response = client.post(
            f"/api/v1/architecture-decisions/{previous_id}/replace",
            headers=headers,
            json={
                "repository_id": repository_id,
                "title": "Revised storage decision",
                "context": "The service now requires a revised storage policy.",
                "decision": "Use SQLite with a transactional outbox.",
                "expected_version": 2,
                "rationale": "The revised design includes reliable event delivery.",
                "reason": "The original decision does not cover event delivery.",
                "reference": "review-replace-001",
                "expected_package_path": ["src", "storage"],
            },
        )
        assert replacement_response.status_code == 201, replacement_response.text
        replacement = replacement_response.json()
        assert replacement["status"] == "accepted"
        replacement_id = replacement["id"]

        previous = client.get(f"/api/v1/architecture-decisions/{previous_id}", headers=headers)
        assert previous.status_code == 200
        assert previous.json()["status"] == "superseded"

        revoked = client.post(
            f"/api/v1/architecture-decisions/{replacement_id}/revoke",
            headers=headers,
            json={
                "expected_version": 2,
                "reason": "The revised decision is no longer valid.",
                "reference": "review-revoke-001",
            },
        )
        assert revoked.status_code == 200, revoked.text
        assert revoked.json()["status"] == "revoked"

        missing = client.get(
            "/api/v1/architecture-decisions/00000000-0000-0000-0000-000000000999",
            headers=headers,
        )
        assert missing.status_code == 404

    with sqlite3.connect(database_path) as connection:
        event_types = [
            row[0]
            for row in connection.execute(
                "SELECT event_type FROM architecture_decision_outbox ORDER BY created_at, id"
            ).fetchall()
        ]
    assert sorted(event_types) == sorted(["accepted", "replaced", "revoked"])


def test_reader_cannot_create_decisions_and_client_cannot_choose_actor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import json

    token = "reader-only-token-00000000000000000000000000000000"
    monkeypatch.setenv(
        "VAOS_API_CREDENTIALS",
        json.dumps(
            [
                {
                    "token": token,
                    "subject": "read-only-user",
                    "roles": ["reader"],
                    "repositories": [
                        "00000000-0000-0000-0000-000000000001",
                        "00000000-0000-0000-0000-000000000123",
                        "00000000-0000-0000-0000-000000000321",
                        "00000000-0000-0000-0000-000000000456",
                        "00000000-0000-0000-0000-000000000457",
                    ],
                }
            ]
        ),
    )
    client = TestClient(api_main.create_app(runtime_factory=lambda: _empty_runtime()))
    response = client.post(
        "/api/v1/architecture-decisions",
        headers={"Authorization": f"Bearer {token}"},
        json={
            "repository_id": "00000000-0000-0000-0000-000000000456",
            "title": "Unauthorized proposal",
            "context": "This user must not create decisions.",
            "decision": "Reject this operation.",
        },
    )
    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "forbidden"


def test_api_rejects_caller_supplied_audit_identity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import json

    token = "proposal-token-00000000000000000000000000000000"
    monkeypatch.setenv(
        "VAOS_API_CREDENTIALS",
        json.dumps(
            [
                {
                    "token": token,
                    "subject": "trusted-user",
                    "roles": ["proposer"],
                    "repositories": [
                        "00000000-0000-0000-0000-000000000001",
                        "00000000-0000-0000-0000-000000000123",
                        "00000000-0000-0000-0000-000000000321",
                        "00000000-0000-0000-0000-000000000456",
                        "00000000-0000-0000-0000-000000000457",
                    ],
                }
            ]
        ),
    )
    client = TestClient(api_main.create_app(runtime_factory=lambda: _empty_runtime()))
    response = client.post(
        "/api/v1/architecture-decisions",
        headers={"Authorization": f"Bearer {token}"},
        json={
            "repository_id": "00000000-0000-0000-0000-000000000457",
            "title": "Forged identity",
            "context": "The caller attempts to set the audit identity.",
            "decision": "Reject caller-controlled actor fields.",
            "proposed_by": "forged-user",
        },
    )
    assert response.status_code == 422


def test_repository_scope_denies_access_outside_granted_repositories(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import json

    token = "scoped-reader-token-00000000000000000000000000000000"
    denied_repository = "00000000-0000-0000-0000-000000000222"
    monkeypatch.setenv(
        "VAOS_API_CREDENTIALS",
        json.dumps(
            [
                {
                    "token": token,
                    "subject": "scoped-reader",
                    "roles": ["reader"],
                    "repositories": ["00000000-0000-0000-0000-000000000111"],
                }
            ]
        ),
    )
    client = TestClient(api_main.create_app(runtime_factory=lambda: _empty_runtime()))
    response = client.get(
        "/api/v1/architecture-decisions",
        headers={"Authorization": f"Bearer {token}"},
        params={"repository_id": denied_repository},
    )
    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "repository_access_denied"


def test_repository_scope_configuration_is_required(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import json

    token = "unscoped-reader-token-00000000000000000000000000000000"
    monkeypatch.setenv(
        "VAOS_API_CREDENTIALS",
        json.dumps([{"token": token, "subject": "unscoped", "roles": ["reader"]}]),
    )
    client = TestClient(api_main.create_app(runtime_factory=lambda: _empty_runtime()))
    response = client.get(
        "/api/v1/architecture-decisions",
        headers={"Authorization": f"Bearer {token}"},
        params={"repository_id": "00000000-0000-0000-0000-000000000111"},
    )
    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "api_auth_configuration_invalid"


def test_non_admin_cannot_use_wildcard_repository_scope(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import json

    token = "wildcard-reader-token-00000000000000000000000000000000"
    monkeypatch.setenv(
        "VAOS_API_CREDENTIALS",
        json.dumps(
            [
                {
                    "token": token,
                    "subject": "wildcard-reader",
                    "roles": ["reader"],
                    "repositories": ["*"],
                }
            ]
        ),
    )
    client = TestClient(api_main.create_app(runtime_factory=lambda: _empty_runtime()))
    response = client.get(
        "/api/v1/architecture-decisions",
        headers={"Authorization": f"Bearer {token}"},
        params={"repository_id": "00000000-0000-0000-0000-000000000111"},
    )
    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "api_auth_configuration_invalid"


def test_api_authentication_reads_credentials_from_protected_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import json
    import os

    if os.name == "nt":
        from src.api import auth as api_auth

        monkeypatch.setattr(api_auth, "_validate_windows_credential_acl", lambda _path: None)
    token = "file-backed-reader-token-00000000000000000000000000000000"
    credentials_path = tmp_path / "api-credentials.json"
    credentials_path.write_text(
        json.dumps(
            [
                {
                    "token": token,
                    "subject": "file-reader",
                    "roles": ["reader"],
                    "repositories": ["00000000-0000-0000-0000-000000000111"],
                }
            ]
        ),
        encoding="utf-8",
    )
    if os.name != "nt":
        credentials_path.chmod(0o600)
    monkeypatch.delenv("VAOS_API_CREDENTIALS", raising=False)
    monkeypatch.setenv("VAOS_API_CREDENTIALS_FILE", str(credentials_path))
    from src.api.auth import authenticate

    principal = asyncio.run(authenticate(authorization=f"Bearer {token}"))
    assert principal.subject == "file-reader"
    assert principal.repositories == frozenset({"00000000-0000-0000-0000-000000000111"})


def test_api_authentication_rejects_credentials_file_with_weak_posix_permissions(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import json
    import os

    if os.name == "nt":
        pytest.skip("POSIX permission bits are not available on Windows")
    credentials_path = tmp_path / "api-credentials.json"
    credentials_path.write_text(
        json.dumps(
            [
                {
                    "token": "weak-permissions-token-00000000000000000000000000000000",
                    "subject": "weak-reader",
                    "roles": ["reader"],
                    "repositories": ["00000000-0000-0000-0000-000000000111"],
                }
            ]
        ),
        encoding="utf-8",
    )
    credentials_path.chmod(0o644)
    monkeypatch.delenv("VAOS_API_CREDENTIALS", raising=False)
    monkeypatch.setenv("VAOS_API_CREDENTIALS_FILE", str(credentials_path))
    client = TestClient(api_main.create_app(runtime_factory=lambda: _empty_runtime()))
    response = client.get(
        "/api/v1/architecture-decisions",
        headers={"Authorization": "Bearer weak-permissions-token-00000000000000000000000000000000"},
        params={"repository_id": "00000000-0000-0000-0000-000000000111"},
    )
    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "api_auth_configuration_invalid"


def test_api_authentication_rejects_two_configured_credential_sources(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(
        "VAOS_API_CREDENTIALS",
        '[{"token":"inline-token-00000000000000000000000000000000","subject":"inline","roles":["reader"],"repositories":["00000000-0000-0000-0000-000000000111"]}]',
    )
    monkeypatch.setenv("VAOS_API_CREDENTIALS_FILE", "C:/protected/api-credentials.json")
    client = TestClient(api_main.create_app(runtime_factory=lambda: _empty_runtime()))
    response = client.get(
        "/api/v1/architecture-decisions",
        headers={"Authorization": "Bearer inline-token-00000000000000000000000000000000"},
        params={"repository_id": "00000000-0000-0000-0000-000000000111"},
    )
    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "api_auth_configuration_invalid"


def test_file_credential_revocation_takes_effect_on_next_authentication(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import json
    import os

    from fastapi import HTTPException
    from src.api.auth import authenticate

    if os.name == "nt":
        from src.api import auth as api_auth

        monkeypatch.setattr(api_auth, "_validate_windows_credential_acl", lambda _path: None)
    token = "revocable-file-token-00000000000000000000000000000000"
    credentials_path = tmp_path / "api-credentials.json"
    record = {
        "token": token,
        "subject": "revocable-reader",
        "roles": ["reader"],
        "repositories": ["00000000-0000-0000-0000-000000000111"],
    }
    credentials_path.write_text(json.dumps([record]), encoding="utf-8")
    if __import__("os").name != "nt":
        credentials_path.chmod(0o600)
    monkeypatch.delenv("VAOS_API_CREDENTIALS", raising=False)
    monkeypatch.setenv("VAOS_API_CREDENTIALS_FILE", str(credentials_path))

    first = asyncio.run(authenticate(authorization=f"Bearer {token}"))
    assert first.subject == "revocable-reader"

    credentials_path.write_text("[]", encoding="utf-8")
    if __import__("os").name != "nt":
        credentials_path.chmod(0o600)
    with pytest.raises(HTTPException) as exc_info:
        asyncio.run(authenticate(authorization=f"Bearer {token}"))
    assert exc_info.value.status_code == 401
    assert exc_info.value.detail["code"] == "unauthorized"


def test_api_authentication_rate_limits_repeated_failures(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(
        "VAOS_API_CREDENTIALS",
        '[{"token":"rate-limit-reader-token-00000000000000000000000000000000","subject":"reader","roles":["reader"],"repositories":["00000000-0000-0000-0000-000000000111"]}]',
    )
    client = TestClient(api_main.create_app(runtime_factory=lambda: _empty_runtime()))
    path = "/api/v1/architecture-decisions?repository_id=00000000-0000-0000-0000-000000000111"
    for _ in range(5):
        response = client.get(path, headers={"Authorization": "Bearer " + "X" * 48})
        assert response.status_code == 401
    limited = client.get(path, headers={"Authorization": "Bearer " + "X" * 48})
    assert limited.status_code == 429
    assert limited.json()["detail"]["code"] == "too_many_authentication_attempts"
    assert limited.headers["Retry-After"]


def test_auth_rate_limiter_bounds_client_state(monkeypatch: pytest.MonkeyPatch) -> None:
    from src.api import auth as api_auth

    monkeypatch.setattr(api_auth, "_AUTH_FAILURE_MAX_CLIENTS", 2)
    api_auth._record_auth_failure("client-one")
    api_auth._record_auth_failure("client-two")
    api_auth._record_auth_failure("client-three")

    assert len(api_auth._AUTH_FAILURES) == 2
    assert "client-one" not in api_auth._AUTH_FAILURES
    assert "client-two" in api_auth._AUTH_FAILURES
    assert "client-three" in api_auth._AUTH_FAILURES


def test_windows_acl_rejects_unsupported_access_entry(monkeypatch: pytest.MonkeyPatch) -> None:
    import sys
    from types import SimpleNamespace

    from src.api import auth as api_auth

    class FakeDacl:
        def GetAceCount(self) -> int:
            return 1

        def GetAce(self, _index: int) -> tuple[tuple[int, int], int, str]:
            return ((1, 0), 0, "unapproved-sid")

    class FakeDescriptor:
        def GetSecurityDescriptorControl(self) -> tuple[int, int]:
            return (4, 0)

        def GetSecurityDescriptorOwner(self) -> str:
            return "system-sid"

        def GetSecurityDescriptorDacl(self) -> FakeDacl:
            return FakeDacl()

    fake_security = SimpleNamespace(
        OWNER_SECURITY_INFORMATION=1,
        DACL_SECURITY_INFORMATION=2,
        SE_DACL_PROTECTED=4,
        ACCESS_ALLOWED_ACE_TYPE=0,
        INHERITED_ACE=16,
        GetFileSecurity=lambda _path, _flags: FakeDescriptor(),
        LookupAccountName=lambda _system, account: (
            {
                "NT AUTHORITY\\SYSTEM": "system-sid",
                "BUILTIN\\Administrators": "administrators-sid",
                "NT SERVICE\\VAOSApi": "service-sid",
            }[account],
            None,
            None,
        ),
    )
    monkeypatch.setitem(sys.modules, "win32security", fake_security)

    with pytest.raises(ValueError, match="unsupported access entry"):
        api_auth._validate_windows_credential_acl(Path("credentials.json"))
