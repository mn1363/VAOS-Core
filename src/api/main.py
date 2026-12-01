"""The HTTP transport entry point for VAOS.

`GET /health` remains a public process-liveness check. The authenticated
architecture-decision routes use a workflow and Runtime built from one shared
storage bundle. The ASGI lifespan starts managed services before serving requests
and stops them before it closes their backing resources.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI

from src.bootstrap.architecture_decisions import (
    ArchitectureDecisionWorkflow,
    build_architecture_decision_api_context,
    build_architecture_decision_outbox_runtime_from_config,
)
from src.core.protocols import SupportsAsyncClose
from src.runtime.runtime import Runtime

from .architecture_decisions import router as architecture_decisions_router

#: Public process-liveness path.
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
ContextFactory = Callable[
    [], Awaitable[tuple[Runtime, SupportsAsyncClose | None, ArchitectureDecisionWorkflow]]
]


def create_app(
    *,
    runtime_factory: RuntimeFactory | None = None,
    context_factory: ContextFactory | None = None,
) -> FastAPI:
    """Construct the API layer's ASGI application.

    Registers the public liveness route and the authenticated architecture-decision router.
    Builds a plain `FastAPI` instance directly; no dependency-injection container, plugin
    registry, or `infrastructure` package is constructed or referenced.

    Args:
        runtime_factory: Optional async factory for the application Runtime and its backing
            resource. The default factory enables the durable outbox worker for SQLite and
            PostgreSQL; the filesystem backend has no transactional outbox worker.

    Returns:
        A fully configured `FastAPI` application, ready for `uvicorn` to serve.
    """
    # `docs_url`/`redoc_url`/`openapi_url` are FastAPI's own auto-registered interactive-docs
    # routes, on by default. Keep API documentation disabled until an explicit
    # documentation and access-control policy is defined.
    factory = runtime_factory or build_architecture_decision_outbox_runtime_from_config
    context_builder = context_factory or build_architecture_decision_api_context

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        workflow: ArchitectureDecisionWorkflow | None = None
        if runtime_factory is None:
            runtime, resource, workflow = await context_builder()
        else:
            runtime, resource = await factory()
        app.state.architecture_decision_workflow = workflow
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
                app.state.architecture_decision_workflow = None

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.add_api_route(_HEALTH_PATH, health, methods=["GET"])
    app.include_router(architecture_decisions_router)
    return app


#: The ASGI application `uvicorn` serves, e.g. `uvicorn src.api.main:app`.
app = create_app()


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=8000)
