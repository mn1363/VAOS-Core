from copy import deepcopy
from uuid import uuid4

import pytest
from src.application.architecture_decisions import ArchitectureDecisionService
from src.core.exceptions import NotFoundError, ValidationError
from src.domain.architecture_decisions import ArchitectureDecision, ArchitectureDecisionStatus
from src.domain.interfaces import ArchitectureDecisionStore


class MemoryStore(ArchitectureDecisionStore):
    def __init__(self):
        self.items = {}
        self.conflict = False

    async def get(self, decision_id):
        item = self.items.get(decision_id)
        return deepcopy(item) if item is not None else None

    async def add(self, decision):
        self.items[decision.id] = deepcopy(decision)

    async def list_by_repository(self, repository_id):
        return [x for x in self.items.values() if x.repository_id == repository_id]

    async def compare_and_swap(self, decision, *, expected_version):
        current = self.items.get(decision.id)
        if self.conflict or current is None or current.version != expected_version:
            return False
        if decision.version != expected_version + 1:
            return False
        self.items[decision.id] = deepcopy(decision)
        return True

    async def replace_accepted(self, previous_id, *, expected_version, previous, replacement):
        current = self.items.get(previous_id)
        if self.conflict or current is None or current.version != expected_version:
            return False
        if replacement.id in self.items or previous.version != expected_version + 1:
            return False
        if replacement.version != 2:
            return False
        self.items[previous_id] = deepcopy(previous)
        self.items[replacement.id] = deepcopy(replacement)
        return True


def make_decision():
    return ArchitectureDecision(
        repository_id=uuid4(),
        title="Decision",
        context="Context",
        decision="Use a port",
        proposed_by="architect",
    )


@pytest.mark.asyncio
async def test_propose_accept_and_read():
    service = ArchitectureDecisionService(MemoryStore())
    item = await service.propose(make_decision())
    accepted = await service.accept(
        item.id, expected_version=1, actor="reviewer", rationale="Sound", reference="ADR-1"
    )
    assert accepted.status is ArchitectureDecisionStatus.ACCEPTED
    assert accepted.version == 2
    assert (await service.get(item.id)).history == accepted.history


@pytest.mark.asyncio
async def test_reject_and_revoke_lifecycle():
    service = ArchitectureDecisionService(MemoryStore())
    rejected = await service.propose(make_decision())
    rejected = await service.reject(
        rejected.id, expected_version=1, actor="reviewer", reason="Weak evidence", reference="REV-2"
    )
    assert rejected.status is ArchitectureDecisionStatus.REJECTED
    assert rejected.rejection_reason == "Weak evidence"
    accepted = await service.propose(make_decision())
    accepted = await service.accept(
        accepted.id, expected_version=1, actor="reviewer", rationale="Approved", reference="ADR-3"
    )
    revoked = await service.revoke(
        accepted.id,
        expected_version=2,
        actor="maintainer",
        reason="Security issue",
        reference="INC-4",
    )
    assert revoked.status is ArchitectureDecisionStatus.REVOKED
    assert revoked.version == 3


@pytest.mark.asyncio
async def test_stale_version_and_atomic_store_conflict_are_rejected():
    store = MemoryStore()
    service = ArchitectureDecisionService(store)
    item = await service.propose(make_decision())
    with pytest.raises(ValidationError, match="version conflict"):
        await service.accept(
            item.id, expected_version=2, actor="reviewer", rationale="Approved", reference="ADR-5"
        )
    store.conflict = True
    with pytest.raises(ValidationError, match="changed during transition"):
        await service.accept(
            item.id, expected_version=1, actor="reviewer", rationale="Approved", reference="ADR-5"
        )


@pytest.mark.asyncio
async def test_not_found_and_repository_listing():
    store = MemoryStore()
    service = ArchitectureDecisionService(store)
    item = make_decision()
    await service.propose(item)
    assert await service.list_by_repository(item.repository_id) == [item]
    with pytest.raises(NotFoundError):
        await service.get(uuid4())


@pytest.mark.asyncio
async def test_replace_is_atomic_and_links_both_decisions():
    store = MemoryStore()
    service = ArchitectureDecisionService(store)
    old = make_decision()
    await service.propose(old)
    await service.accept(
        old.id, expected_version=1, actor="reviewer", rationale="Approved", reference="ADR-6"
    )
    replacement = ArchitectureDecision(
        repository_id=old.repository_id,
        title="Replacement",
        context="New context",
        decision="Use a different port",
        proposed_by="architect",
    )
    result = await service.replace(
        old.id,
        replacement,
        expected_version=2,
        actor="reviewer",
        rationale="Improved",
        reason="New constraints",
        reference="ADR-7",
    )
    saved_old = await service.get(old.id)
    saved_new = await service.get(replacement.id)
    assert saved_old.status is ArchitectureDecisionStatus.SUPERSEDED
    assert saved_old.superseded_by_id == replacement.id
    assert saved_new.status is ArchitectureDecisionStatus.ACCEPTED
    assert saved_new.supersedes_id == old.id
    assert result.version == 2


@pytest.mark.asyncio
async def test_replace_conflict_changes_neither_decision():
    store = MemoryStore()
    service = ArchitectureDecisionService(store)
    old = make_decision()
    await service.propose(old)
    await service.accept(
        old.id, expected_version=1, actor="reviewer", rationale="Approved", reference="ADR-8"
    )
    replacement = ArchitectureDecision(
        repository_id=old.repository_id,
        title="Replacement",
        context="New context",
        decision="Use a different port",
        proposed_by="architect",
    )
    store.conflict = True
    with pytest.raises(ValidationError, match="neither decision was changed"):
        await service.replace(
            old.id,
            replacement,
            expected_version=2,
            actor="reviewer",
            rationale="Improved",
            reason="New constraints",
            reference="ADR-9",
        )
    saved_old = await service.get(old.id)
    assert saved_old.status is ArchitectureDecisionStatus.ACCEPTED
    assert await service.get(replacement.id) if replacement.id in store.items else True
    assert replacement.id not in store.items
