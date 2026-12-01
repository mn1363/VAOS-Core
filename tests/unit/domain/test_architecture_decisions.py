from uuid import uuid4

import pytest
from src.core.exceptions import ValidationError
from src.domain.architecture_decisions import ArchitectureDecision, ArchitectureDecisionStatus


def make_decision() -> ArchitectureDecision:
    return ArchitectureDecision(
        repository_id=uuid4(),
        title="Separate domain and storage concerns",
        context="The current module has mixed responsibilities.",
        decision="Create an explicit domain port.",
        proposed_by="architect@example.test",
    )


def test_decision_starts_proposed_with_version_one() -> None:
    decision = make_decision()
    assert decision.status is ArchitectureDecisionStatus.PROPOSED
    assert decision.version == 1
    assert decision.history == ()


def test_accept_records_reviewer_reference_history_and_version() -> None:
    decision = make_decision()
    decision.accept(
        actor="reviewer@example.test", rationale="Meets domain boundaries", reference="PR-42"
    )
    assert decision.status is ArchitectureDecisionStatus.ACCEPTED
    assert decision.decided_by == "reviewer@example.test"
    assert decision.decision_reference == "PR-42"
    assert decision.decided_at is not None
    assert decision.version == 2
    assert decision.history[0].to_status is ArchitectureDecisionStatus.ACCEPTED


def test_reject_records_reason_and_is_terminal() -> None:
    decision = make_decision()
    decision.reject(actor="reviewer", reason="Insufficient evidence", reference="REVIEW-8")
    assert decision.status is ArchitectureDecisionStatus.REJECTED
    assert decision.rejection_reason == "Insufficient evidence"
    with pytest.raises(ValidationError):
        decision.accept(actor="reviewer", rationale="changed", reference="REVIEW-9")


def test_accepted_decision_can_be_superseded() -> None:
    decision = make_decision()
    replacement_id = uuid4()
    decision.accept(actor="reviewer", rationale="Approved", reference="ADR-2")
    decision.supersede(
        replacement_id=replacement_id, actor="architect", reason="New design", reference="ADR-3"
    )
    assert decision.status is ArchitectureDecisionStatus.SUPERSEDED
    assert decision.superseded_by_id == replacement_id
    assert decision.version == 3
    assert [event.to_status for event in decision.history] == [
        ArchitectureDecisionStatus.ACCEPTED,
        ArchitectureDecisionStatus.SUPERSEDED,
    ]


def test_accepted_decision_can_be_revoked() -> None:
    decision = make_decision()
    decision.accept(actor="reviewer", rationale="Approved", reference="ADR-2")
    decision.revoke(actor="maintainer", reason="Security issue", reference="INC-11")
    assert decision.status is ArchitectureDecisionStatus.REVOKED
    assert decision.revoked_by == "maintainer"
    assert decision.revocation_reason == "Security issue"
    assert decision.revoked_at is not None


@pytest.mark.parametrize("transition", ["accept", "reject"])
def test_transition_requires_actor_reason_and_reference(transition: str) -> None:
    decision = make_decision()
    with pytest.raises(ValidationError):
        if transition == "accept":
            decision.accept(actor=" ", rationale="ok", reference="REF")
        else:
            decision.reject(actor="reviewer", reason=" ", reference="REF")


def test_only_accepted_decisions_can_be_revoked_or_superseded() -> None:
    decision = make_decision()
    with pytest.raises(ValidationError):
        decision.revoke(actor="maintainer", reason="reason", reference="REF")
    with pytest.raises(ValidationError):
        decision.supersede(
            replacement_id=uuid4(), actor="maintainer", reason="reason", reference="REF"
        )


def test_supersede_rejects_self_reference() -> None:
    decision = make_decision()
    decision.accept(actor="reviewer", rationale="Approved", reference="ADR-2")
    with pytest.raises(ValidationError):
        decision.supersede(
            replacement_id=decision.id, actor="maintainer", reason="replace", reference="REF"
        )


def test_transition_audit_event_is_immutable() -> None:
    decision = make_decision()
    decision.accept(actor="reviewer", rationale="Approved", reference="ADR-2")
    with pytest.raises((AttributeError, TypeError)):
        decision.history[0].reason = "rewritten"  # type: ignore[misc]
