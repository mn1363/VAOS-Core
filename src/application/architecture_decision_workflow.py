"""Application port for the architecture-decision HTTP workflow."""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable
from uuid import UUID


@runtime_checkable
class ArchitectureDecisionWorkflowPort(Protocol):
    """Operations required by delivery adapters to manage architecture decisions."""

    async def create_proposal(self, **kwargs: Any) -> Any: ...

    async def get(self, decision_id: UUID) -> Any: ...

    async def list_by_repository(self, repository_id: UUID) -> Any: ...

    async def accept(self, decision_id: UUID, **kwargs: Any) -> Any: ...

    async def reject(self, decision_id: UUID, **kwargs: Any) -> Any: ...

    async def revoke(self, decision_id: UUID, **kwargs: Any) -> Any: ...

    async def replace_new(self, previous_id: UUID, **kwargs: Any) -> Any: ...
