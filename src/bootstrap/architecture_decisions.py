import asyncio
from collections.abc import Sequence
from uuid import UUID

from src.application.architecture_decision_memory import ArchitectureDecisionMemoryProjector
from src.application.architecture_decision_outbox import (
    ArchitectureDecisionOutboxProcessor,
    ArchitectureDecisionOutboxStore,
)
from src.application.architecture_decisions import ArchitectureDecisionService
from src.bootstrap.wiring import build_storage
from src.core.config import AppConfig, load_config
from src.core.exceptions import ValidationError
from src.core.logging import get_logger
from src.core.protocols import SupportsAsyncClose, SupportsLifecycle
from src.domain.architecture_decision_outbox import ArchitectureDecisionOutboxEvent
from src.domain.architecture_decisions import ArchitectureDecision
from src.runtime.runtime import Runtime

_logger = get_logger("bootstrap.architecture_decisions")


class ArchitectureDecisionWorkflow:
    """Coordinate decision persistence with its separate approved-memory projection."""

    def __init__(
        self,
        decisions: ArchitectureDecisionService,
        memory: ArchitectureDecisionMemoryProjector,
    ) -> None:
        self._decisions = decisions
        self._memory = memory

    async def propose(self, decision: ArchitectureDecision) -> ArchitectureDecision:
        return await self._decisions.propose(decision)

    async def create_proposal(
        self, *, repository_id: UUID, title: str, context: str, decision: str, proposed_by: str
    ) -> ArchitectureDecision:
        return await self._decisions.propose(
            ArchitectureDecision(
                repository_id=repository_id,
                title=title,
                context=context,
                decision=decision,
                proposed_by=proposed_by,
            )
        )

    async def replace_new(
        self,
        previous_id: UUID,
        *,
        repository_id: UUID,
        title: str,
        context: str,
        decision: str,
        proposed_by: str,
        expected_version: int,
        actor: str,
        rationale: str,
        reason: str,
        reference: str,
        expected_package_path: Sequence[str],
    ) -> ArchitectureDecision:
        replacement = ArchitectureDecision(
            repository_id=repository_id,
            title=title,
            context=context,
            decision=decision,
            proposed_by=proposed_by,
        )
        return await self.replace(
            previous_id,
            replacement,
            expected_version=expected_version,
            actor=actor,
            rationale=rationale,
            reason=reason,
            reference=reference,
            expected_package_path=expected_package_path,
        )

    async def get(self, decision_id: UUID) -> ArchitectureDecision:
        return await self._decisions.get(decision_id)

    async def list_by_repository(self, repository_id: UUID) -> list[ArchitectureDecision]:
        return await self._decisions.list_by_repository(repository_id)

    async def accept(
        self,
        decision_id: UUID,
        *,
        expected_version: int,
        actor: str,
        rationale: str,
        reference: str,
        expected_package_path: Sequence[str],
    ) -> ArchitectureDecision:
        """Accept and project a decision with an explicit package scope."""
        self._require_scope(expected_package_path)
        decision = await self._decisions.accept(
            decision_id,
            expected_version=expected_version,
            actor=actor,
            rationale=rationale,
            reference=reference,
            outbox_event=lambda accepted: ArchitectureDecisionOutboxEvent.accepted(
                accepted, expected_package_path=tuple(expected_package_path)
            ),
        )
        if not hasattr(self._decisions._store, "compare_and_swap_with_outbox"):
            await self._memory.project_accepted(
                decision, expected_package_path=expected_package_path
            )
        return decision

    async def reject(
        self,
        decision_id: UUID,
        *,
        expected_version: int,
        actor: str,
        reason: str,
        reference: str,
    ) -> ArchitectureDecision:
        """Reject a proposal. Rejected decisions are never projected."""
        return await self._decisions.reject(
            decision_id,
            expected_version=expected_version,
            actor=actor,
            reason=reason,
            reference=reference,
        )

    async def revoke(
        self,
        decision_id: UUID,
        *,
        expected_version: int,
        actor: str,
        reason: str,
        reference: str,
    ) -> ArchitectureDecision:
        """Revoke a decision and deactivate its existing memory projection."""
        decision = await self._decisions.revoke(
            decision_id,
            expected_version=expected_version,
            actor=actor,
            reason=reason,
            reference=reference,
            outbox_event=lambda revoked: ArchitectureDecisionOutboxEvent.revoked(revoked),
        )
        if not hasattr(self._decisions._store, "compare_and_swap_with_outbox"):
            await self._memory.project_revocation(decision)
        return decision

    async def replace(
        self,
        previous_id: UUID,
        replacement: ArchitectureDecision,
        *,
        expected_version: int,
        actor: str,
        rationale: str,
        reason: str,
        reference: str,
        expected_package_path: Sequence[str],
    ) -> ArchitectureDecision:
        """Atomically replace the decision, then project the memory replacement."""
        self._require_scope(expected_package_path)
        replacement = await self._decisions.replace(
            previous_id,
            replacement,
            expected_version=expected_version,
            actor=actor,
            rationale=rationale,
            reason=reason,
            reference=reference,
            outbox_event=lambda old, new: ArchitectureDecisionOutboxEvent.replaced(
                old, new, expected_package_path=tuple(expected_package_path)
            ),
        )
        if not hasattr(self._decisions._store, "replace_accepted_with_outbox"):
            previous = await self._decisions.get(previous_id)
            await self._memory.project_replacement(
                previous, replacement, expected_package_path=expected_package_path
            )
        return replacement

    async def reconcile_accepted(
        self, decision_id: UUID, *, expected_package_path: Sequence[str]
    ) -> UUID | None:
        """Retry a failed acceptance projection from the persisted decision."""
        decision = await self._decisions.get(decision_id)
        return await self._memory.project_accepted(
            decision, expected_package_path=expected_package_path
        )

    async def reconcile_replacement(
        self,
        previous_id: UUID,
        replacement_id: UUID,
        *,
        expected_package_path: Sequence[str],
    ) -> UUID:
        """Retry a failed replacement projection from both persisted decisions."""
        previous = await self._decisions.get(previous_id)
        replacement = await self._decisions.get(replacement_id)
        return await self._memory.project_replacement(
            previous, replacement, expected_package_path=expected_package_path
        )

    async def reconcile_revocation(self, decision_id: UUID) -> UUID | None:
        """Retry a failed revocation projection from the persisted decision."""
        decision = await self._decisions.get(decision_id)
        return await self._memory.project_revocation(decision)

    @staticmethod
    def _require_scope(path: Sequence[str]) -> None:
        if not path or any(not isinstance(part, str) or not part.strip() for part in path):
            raise ValidationError("expected_package_path must contain non-empty path segments")


class ArchitectureDecisionOutboxWorker(SupportsLifecycle):
    """Run the durable outbox processor as an explicitly managed runtime service."""

    def __init__(
        self, processor: ArchitectureDecisionOutboxProcessor, *, poll_interval_seconds: float = 2.0
    ) -> None:
        if poll_interval_seconds <= 0:
            raise ValueError("poll_interval_seconds must be positive")
        self._processor = processor
        self._interval = poll_interval_seconds
        self._stop_event = asyncio.Event()
        self._task: asyncio.Task[None] | None = None

    async def start(self) -> None:
        """Start polling. Repeated calls while active have no effect."""
        if self._task is not None and not self._task.done():
            return
        self._stop_event = asyncio.Event()
        self._task = asyncio.create_task(self._run(), name="architecture-decision-outbox")

    async def stop(self) -> None:
        """Stop polling and wait for the current processing cycle to finish."""
        task = self._task
        if task is None:
            return
        self._stop_event.set()
        await task
        self._task = None

    async def _run(self) -> None:
        while not self._stop_event.is_set():
            try:
                await self._processor.process_once()
            except Exception:
                _logger.exception("architecture decision outbox processing cycle failed")
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=self._interval)
            except TimeoutError:
                continue


def build_architecture_decision_outbox_worker(
    store: ArchitectureDecisionOutboxStore,
    projector: ArchitectureDecisionMemoryProjector,
    *,
    poll_interval_seconds: float = 2.0,
) -> ArchitectureDecisionOutboxWorker:
    """Build the worker for registration with the application's Runtime."""
    processor = ArchitectureDecisionOutboxProcessor(store, projector)
    return ArchitectureDecisionOutboxWorker(processor, poll_interval_seconds=poll_interval_seconds)


def build_architecture_decision_outbox_runtime(
    store: ArchitectureDecisionOutboxStore,
    projector: ArchitectureDecisionMemoryProjector,
    *,
    poll_interval_seconds: float = 2.0,
) -> Runtime:
    """Build a Runtime that starts and stops the durable outbox worker."""
    worker = build_architecture_decision_outbox_worker(
        store, projector, poll_interval_seconds=poll_interval_seconds
    )
    return Runtime([worker])


async def build_architecture_decision_outbox_runtime_from_config(
    config: AppConfig | None = None,
) -> tuple[Runtime, SupportsAsyncClose | None]:
    """Build the API-managed outbox runtime and its backing-resource handle.

    The filesystem backend has no transactional outbox driver, so it receives an
    empty Runtime. SQLite and PostgreSQL provide the durable outbox and share the
    same connection with the memory projector. The caller owns resource shutdown.
    """
    resolved_config = config if config is not None else load_config()
    backend = str(resolved_config.get("storage.backend", "filesystem"))
    if backend == "filesystem":
        return Runtime([]), None

    storage = await build_storage(resolved_config)
    outbox_store = storage.architecture_decision_outbox_store
    if outbox_store is None:
        if storage.resource is not None:
            await storage.resource.aclose()
        raise RuntimeError(f"storage backend '{backend}' has no architecture decision outbox")

    projector = ArchitectureDecisionMemoryProjector(storage.memory_store)
    runtime = build_architecture_decision_outbox_runtime(outbox_store, projector)
    return runtime, storage.resource


async def build_architecture_decision_api_context(
    config: AppConfig | None = None,
) -> tuple[Runtime, SupportsAsyncClose | None, ArchitectureDecisionWorkflow]:
    """Build API workflow and outbox runtime over one shared storage bundle."""
    from src.application.architecture_decision_memory import ArchitectureDecisionMemoryProjector

    resolved_config = config if config is not None else load_config()
    storage = await build_storage(resolved_config)
    if storage.architecture_decision_store is None:
        if storage.resource is not None:
            await storage.resource.aclose()
        raise RuntimeError("configured storage backend has no architecture decision store")
    projector = ArchitectureDecisionMemoryProjector(storage.memory_store)
    service = ArchitectureDecisionService(storage.architecture_decision_store)
    workflow = ArchitectureDecisionWorkflow(service, projector)
    runtime = (
        build_architecture_decision_outbox_runtime(
            storage.architecture_decision_outbox_store, projector
        )
        if storage.architecture_decision_outbox_store is not None
        else Runtime([])
    )
    return runtime, storage.resource, workflow
