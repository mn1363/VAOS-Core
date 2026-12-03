"""Authenticated HTTP endpoints for the architecture-decision workflow."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from pydantic import BaseModel, ConfigDict, Field

from src.application.architecture_decision_workflow import ArchitectureDecisionWorkflowPort
from src.core.exceptions import NotFoundError, ValidationError

from .auth import Principal, authenticate, require_repository_access, require_roles


class StrictRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ProposalBody(StrictRequest):
    repository_id: UUID
    title: str = Field(min_length=1, max_length=300)
    context: str = Field(min_length=1)
    decision: str = Field(min_length=1)


class TransitionBody(StrictRequest):
    expected_version: int = Field(ge=1)
    reference: str = Field(min_length=1, max_length=1000)


class AcceptBody(TransitionBody):
    rationale: str = Field(min_length=1)
    expected_package_path: list[str] = Field(min_length=1)


class RejectBody(TransitionBody):
    reason: str = Field(min_length=1)


class RevokeBody(TransitionBody):
    reason: str = Field(min_length=1)


class ReplaceBody(TransitionBody):
    rationale: str = Field(min_length=1)
    reason: str = Field(min_length=1)
    expected_package_path: list[str] = Field(min_length=1)
    title: str = Field(min_length=1, max_length=300)
    context: str = Field(min_length=1)
    decision: str = Field(min_length=1)
    repository_id: UUID


async def _authorized_decision(request: Request, decision_id: UUID, principal: Principal) -> Any:
    try:
        decision = await _workflow(request).get(decision_id)
    except NotFoundError as exc:
        raise HTTPException(
            status_code=404, detail={"code": "not_found", "message": str(exc)}
        ) from exc
    require_repository_access(principal, decision.repository_id)
    return decision


def _workflow(request: Request) -> ArchitectureDecisionWorkflowPort:
    workflow = getattr(request.app.state, "architecture_decision_workflow", None)
    if not isinstance(workflow, ArchitectureDecisionWorkflowPort):
        raise HTTPException(status_code=503, detail="Architecture decision service is unavailable")
    return workflow


async def _call(operation: Any) -> Any:
    try:
        result = await operation
    except NotFoundError as exc:
        raise HTTPException(
            status_code=404, detail={"code": "not_found", "message": str(exc)}
        ) from exc
    except ValidationError as exc:
        raise HTTPException(
            status_code=409, detail={"code": "decision_conflict", "message": str(exc)}
        ) from exc
    return jsonable_encoder(result)


reader_access = Depends(require_roles("reader"))
proposer_access = Depends(require_roles("proposer"))
reviewer_access = Depends(require_roles("reviewer"))


router = APIRouter(
    prefix="/api/v1/architecture-decisions",
    tags=["architecture-decisions"],
    dependencies=[Depends(authenticate)],
)


@router.post("", status_code=201)
async def propose(
    body: ProposalBody, request: Request, principal: Principal = proposer_access
) -> Any:
    require_repository_access(principal, body.repository_id)
    return await _call(
        _workflow(request).create_proposal(
            repository_id=body.repository_id,
            title=body.title,
            context=body.context,
            decision=body.decision,
            proposed_by=principal.subject,
        )
    )


@router.get("")
async def list_decisions(
    repository_id: UUID, request: Request, principal: Principal = reader_access
) -> Any:
    require_repository_access(principal, repository_id)
    return await _call(_workflow(request).list_by_repository(repository_id))


@router.get("/{decision_id}")
async def get_decision(
    decision_id: UUID, request: Request, principal: Principal = reader_access
) -> Any:
    decision = await _authorized_decision(request, decision_id, principal)
    return jsonable_encoder(decision)


@router.post("/{decision_id}/accept")
async def accept(
    decision_id: UUID,
    body: AcceptBody,
    request: Request,
    principal: Principal = reviewer_access,
) -> Any:
    await _authorized_decision(request, decision_id, principal)
    return await _call(
        _workflow(request).accept(
            decision_id,
            expected_version=body.expected_version,
            actor=principal.subject,
            rationale=body.rationale,
            reference=body.reference,
            expected_package_path=body.expected_package_path,
        )
    )


@router.post("/{decision_id}/reject")
async def reject(
    decision_id: UUID,
    body: RejectBody,
    request: Request,
    principal: Principal = reviewer_access,
) -> Any:
    await _authorized_decision(request, decision_id, principal)
    return await _call(
        _workflow(request).reject(
            decision_id,
            expected_version=body.expected_version,
            actor=principal.subject,
            reason=body.reason,
            reference=body.reference,
        )
    )


@router.post("/{decision_id}/revoke")
async def revoke(
    decision_id: UUID,
    body: RevokeBody,
    request: Request,
    principal: Principal = reviewer_access,
) -> Any:
    await _authorized_decision(request, decision_id, principal)
    return await _call(
        _workflow(request).revoke(
            decision_id,
            expected_version=body.expected_version,
            actor=principal.subject,
            reason=body.reason,
            reference=body.reference,
        )
    )


@router.post("/{decision_id}/replace", status_code=201)
async def replace(
    decision_id: UUID,
    body: ReplaceBody,
    request: Request,
    principal: Principal = reviewer_access,
) -> Any:
    await _authorized_decision(request, decision_id, principal)
    require_repository_access(principal, body.repository_id)
    return await _call(
        _workflow(request).replace_new(
            decision_id,
            repository_id=body.repository_id,
            title=body.title,
            context=body.context,
            decision=body.decision,
            proposed_by=principal.subject,
            expected_version=body.expected_version,
            actor=principal.subject,
            rationale=body.rationale,
            reason=body.reason,
            reference=body.reference,
            expected_package_path=body.expected_package_path,
        )
    )
