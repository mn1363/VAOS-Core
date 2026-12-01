"""The HTTP transport entry point for VAOS.

`health` remains a pure process-liveness check. The ASGI lifespan owns the
application Runtime: it starts managed services before serving requests, stops
them before it closes their backing resources, and leaves route behavior unchanged.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI

from src.bootstrap.architecture_decisions import (
    build_architecture_decision_outbox_runtime_from_config,
)
from src.core.protocols import SupportsAsyncClose
from src.runtime.runtime import Runtime

#: HTTP path this layer's one Phase 17 operation is registered under.
_HEALTH_PATH = "/health"


async def health() -> dict[str, str]:
    """Report this process's own liveness.

    Reaching this function's body at all is the liveness signal itself -- it calls nothing else
    and cannot raise. See this module's own docstring for why a readiness check (verifying a
    configured backend is actually reachable) is a different, larger contract Phase 17's
    confirmed scope does not include.

    Returns:
        A minimal mapping reporting the process as healthy.
    """
    return {"status": "healthy"}


RuntimeFactory = Callable[[], Awaitable[tuple[Runtime, SupportsAsyncClose | None]]]


def create_app(*, runtime_factory: RuntimeFactory | None = None) -> FastAPI:
    """Construct the API layer's ASGI application.

    Registers `health` at `GET /health` -- Phase 17's one confirmed operation -- and nothing
    else. Builds a plain `FastAPI` instance directly; no dependency-injection container, plugin
    registry, or `infrastructure` package is constructed or referenced. See this package's own
    `__init__.py` for why.

    Args:
        runtime_factory: Optional async factory for the application Runtime and its backing
            resource. The default factory enables the durable outbox worker for SQLite and
            PostgreSQL; the filesystem backend has no transactional outbox worker.

    Returns:
        A fully configured `FastAPI` application, ready for `uvicorn` to serve.
    """
    # `docs_url`/`redoc_url`/`openapi_url` are FastAPI's own auto-registered interactive-docs
    # routes, on by default. Phase 17's confirmed scope is exactly one endpoint, `GET /health`;
    # disabling these keeps that true literally, not just for hand-written routes.
    factory = runtime_factory or build_architecture_decision_outbox_runtime_from_config

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        runtime, resource = await factory()
        started = False
        try:
            await runtime.start()
            started = True
            yield
        finally:
            try:
                if started:
                    await runtime.stop()
            finally:
                if resource is not None:
                    await resource.aclose()

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.add_api_route(_HEALTH_PATH, health, methods=["GET"])
    return app


#: The ASGI application `uvicorn` serves, e.g. `uvicorn src.api.main:app`.
app = create_app()


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=8000)
