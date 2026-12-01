from copy import deepcopy
from uuid import uuid4

import pytest
from src.application.architecture_decision_memory import ArchitectureDecisionMemoryProjector
from src.application.architecture_decisions import ArchitectureDecisionService
from src.bootstrap.architecture_decisions import ArchitectureDecisionWorkflow
from src.core.exceptions import ValidationError
from src.domain.architecture_decisions import ArchitectureDecision, ArchitectureDecisionStatus
from src.domain.interfaces import ArchitectureDecisionStore
from src.memory.base import MemoryQuery
from src.storage.filesystem.memory import FilesystemMemoryStore


class DecisionStore(ArchitectureDecisionStore):
    def __init__(self):
        self.items = {}

    async def get(self, decision_id):
        item = self.items.get(decision_id)
        return deepcopy(item) if item is not None else None

    async def add(self, decision):
        self.items[decision.id] = deepcopy(decision)

    async def list_by_repository(self, repository_id):
        return [item for item in self.items.values() if item.repository_id == repository_id]

    async def compare_and_swap(self, decision, *, expected_version):
        current = self.items.get(decision.id)
        if current is None or current.version != expected_version:
            return False
        self.items[decision.id] = deepcopy(decision)
        return True

    async def replace_accepted(self, previous_id, *, expected_version, previous, replacement):
        current = self.items.get(previous_id)
        if current is None or current.version != expected_version or replacement.id in self.items:
            return False
        self.items[previous_id] = deepcopy(previous)
        self.items[replacement.id] = deepcopy(replacement)
        return True


def make_decision(*, repository_id=None):
    return ArchitectureDecision(
        repository_id=repository_id or uuid4(),
        title="Use service boundaries",
        context="The repository needs clear ownership.",
        decision="Use application services and domain ports.",
        proposed_by="architect",
    )


@pytest.mark.asyncio
async def test_only_accepted_decision_is_projected_and_provenance_is_retained(tmp_path):
    store = FilesystemMemoryStore(tmp_path)
    projector = ArchitectureDecisionMemoryProjector(store)
    decision = make_decision()
    decision.accept(actor="reviewer", rationale="Approved", reference="ADR-101")

    record_id = await projector.project_accepted(
        decision, expected_package_path=("src", "application")
    )

    record = await store.get(record_id)
    assert record is not None
    assert record.id == decision.id
    assert record.entity_id == decision.repository_id
    assert record.content["expected_package_path"] == ["src", "application"]
    assert record.metadata["approval"]["approved_by"] == "reviewer"
    assert record.metadata["approval"]["reference"] == "ADR-101"
    assert record.metadata["decision_projection"]["decision"] == decision.decision
    assert record.metadata["decision_projection"]["decision_version"] == decision.version
    await store.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status",
    [
        ArchitectureDecisionStatus.PROPOSED,
        ArchitectureDecisionStatus.REJECTED,
    ],
)
async def test_non_accepted_decisions_never_enter_approved_memory(tmp_path, status):
    store = FilesystemMemoryStore(tmp_path)
    projector = ArchitectureDecisionMemoryProjector(store)
    decision = make_decision()
    if status is ArchitectureDecisionStatus.REJECTED:
        decision.reject(actor="reviewer", reason="Insufficient evidence", reference="REV-102")

    result = await projector.project_accepted(decision, expected_package_path=("src", "domain"))

    assert result is None
    assert not await store.exists(decision.id)
    await store.aclose()


@pytest.mark.asyncio
async def test_accepted_projection_is_idempotent(tmp_path):
    store = FilesystemMemoryStore(tmp_path)
    projector = ArchitectureDecisionMemoryProjector(store)
    decision = make_decision()
    decision.accept(actor="reviewer", rationale="Approved", reference="ADR-103")

    first = await projector.project_accepted(decision, expected_package_path=("src", "domain"))
    second = await projector.project_accepted(decision, expected_package_path=("src", "domain"))

    assert first == second == decision.id
    result = await store.query(MemoryQuery(memory_type="architecture_decision"))
    assert result.record_count == 1
    await store.aclose()


@pytest.mark.asyncio
async def test_replacement_supersedes_old_memory_and_retry_is_idempotent(tmp_path):
    store = FilesystemMemoryStore(tmp_path)
    projector = ArchitectureDecisionMemoryProjector(store)
    old = make_decision()
    old.accept(actor="reviewer", rationale="Initial approval", reference="ADR-104")
    await projector.project_accepted(old, expected_package_path=("src", "domain"))

    replacement = make_decision(repository_id=old.repository_id)
    replacement.title = "Revised boundary"
    replacement.decision = "Use a dedicated domain service."
    replacement.supersedes_id = old.id
    replacement.accept(actor="reviewer", rationale="Improved design", reference="ADR-105")
    old.supersede(
        replacement_id=replacement.id,
        actor="reviewer",
        reason="New constraints",
        reference="ADR-105",
    )

    projected_id = await projector.project_replacement(
        old, replacement, expected_package_path=("src", "domain")
    )
    retried_id = await projector.project_replacement(
        old, replacement, expected_package_path=("src", "domain")
    )

    saved_old = await store.get(old.id)
    saved_new = await store.get(replacement.id)
    assert projected_id == retried_id == replacement.id
    assert saved_old is not None and saved_old.metadata["status"] == "superseded"
    assert saved_new is not None
    assert saved_new.metadata["lifecycle"]["supersedes_record_id"] == str(old.id)
    assert saved_new.metadata["decision_projection"]["decision_id"] == str(replacement.id)
    await store.aclose()


@pytest.mark.asyncio
async def test_revocation_deactivates_memory_and_retry_is_idempotent(tmp_path):
    store = FilesystemMemoryStore(tmp_path)
    projector = ArchitectureDecisionMemoryProjector(store)
    decision = make_decision()
    decision.accept(actor="reviewer", rationale="Approved", reference="ADR-106")
    await projector.project_accepted(decision, expected_package_path=("src", "ports"))
    decision.revoke(actor="maintainer", reason="Security concern", reference="INC-107")

    first = await projector.project_revocation(decision)
    second = await projector.project_revocation(decision)

    record = await store.get(decision.id)
    assert first == second == decision.id
    assert record is not None
    assert record.metadata["status"] == "revoked"
    assert record.metadata["lifecycle"]["actor"] == "maintainer"
    await store.aclose()


@pytest.mark.asyncio
async def test_projection_rejects_scope_conflict_without_overwriting_existing_memory(tmp_path):
    store = FilesystemMemoryStore(tmp_path)
    projector = ArchitectureDecisionMemoryProjector(store)
    first = make_decision()
    first.accept(actor="reviewer", rationale="Approved", reference="ADR-108")
    second = make_decision(repository_id=first.repository_id)
    second.accept(actor="reviewer", rationale="Also approved", reference="ADR-109")

    await projector.project_accepted(first, expected_package_path=("src", "domain"))
    with pytest.raises(ValueError, match="already owns"):
        await projector.project_accepted(second, expected_package_path=("src", "domain"))

    assert await store.exists(first.id)
    assert not await store.exists(second.id)
    await store.aclose()


@pytest.mark.asyncio
async def test_application_workflow_projects_after_successful_acceptance(tmp_path):
    memory_store = FilesystemMemoryStore(tmp_path)
    projector = ArchitectureDecisionMemoryProjector(memory_store)
    decision_service = ArchitectureDecisionService(DecisionStore())
    workflow = ArchitectureDecisionWorkflow(decision_service, projector)
    decision = await decision_service.propose(make_decision())

    accepted = await workflow.accept(
        decision.id,
        expected_version=1,
        actor="reviewer",
        rationale="Approved",
        reference="ADR-110",
        expected_package_path=("src", "application"),
    )

    record = await memory_store.get(decision.id)
    assert accepted.status is ArchitectureDecisionStatus.ACCEPTED
    assert record is not None and record.metadata["status"] == "active"
    await memory_store.aclose()


@pytest.mark.asyncio
async def test_application_workflow_requires_explicit_scope_before_acceptance(tmp_path):
    memory_store = FilesystemMemoryStore(tmp_path)
    projector = ArchitectureDecisionMemoryProjector(memory_store)
    decision_service = ArchitectureDecisionService(DecisionStore())
    workflow = ArchitectureDecisionWorkflow(decision_service, projector)
    decision = await decision_service.propose(make_decision())

    with pytest.raises(ValidationError, match="expected_package_path"):
        await workflow.accept(
            decision.id,
            expected_version=1,
            actor="reviewer",
            rationale="Approved",
            reference="ADR-111",
            expected_package_path=(),
        )

    saved = await decision_service.get(decision.id)
    assert saved.status is ArchitectureDecisionStatus.PROPOSED
    assert not await memory_store.exists(decision.id)
    await memory_store.aclose()
