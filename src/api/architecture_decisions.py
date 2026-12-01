"""Authenticated HTTP endpoints for the architecture-decision workflow."""

from __future__ import annotations

import hmac
import os
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from fastapi.encoders import jsonable_encoder
from pydantic import BaseModel, Field

from src.bootstrap.architecture_decisions import ArchitectureDecisionWorkflow
from src.core.exceptions import NotFoundError, ValidationError


class ProposalBody(BaseModel):
    repository_id: UUID
    title: str = Field(min_length=1, max_length=300)
    context: str = Field(min_length=1)
    decision: str = Field(min_length=1)
    proposed_by: str = Field(min_length=1, max_length=200)


class TransitionBody(BaseModel):
    expected_version: int = Field(ge=1)
    actor: str = Field(min_length=1, max_length=200)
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
    proposed_by: str = Field(min_length=1, max_length=200)
    repository_id: UUID


def _require_bearer_token(authorization: Annotated[str | None, Header()] = None) -> None:
    expected = os.environ.get("VAOS_API_BEARER_TOKEN", "").strip()
    if not expected:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "code": "api_auth_not_configured",
                "message": "API authentication is not configured",
            },
        )
    scheme, _, supplied = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not supplied or not hmac.compare_digest(supplied, expected):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"code": "unauthorized", "message": "A valid bearer token is required"},
            headers={"WWW-Authenticate": "Bearer"},
        )


def _workflow(request: Request) -> ArchitectureDecisionWorkflow:
    workflow = getattr(request.app.state, "architecture_decision_workflow", None)
    if not isinstance(workflow, ArchitectureDecisionWorkflow):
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


router = APIRouter(
    prefix="/api/v1/architecture-decisions",
    tags=["architecture-decisions"],
    dependencies=[Depends(_require_bearer_token)],
)


@router.post("", status_code=201)
async def propose(body: ProposalBody, request: Request) -> Any:
    workflow = _workflow(request)
    return await _call(
        workflow.create_proposal(
            repository_id=body.repository_id,
            title=body.title,
            context=body.context,
            decision=body.decision,
            proposed_by=body.proposed_by,
        )
    )


@router.get("")
async def list_decisions(repository_id: UUID, request: Request) -> Any:
    return await _call(_workflow(request).list_by_repository(repository_id))


@router.get("/{decision_id}")
async def get_decision(decision_id: UUID, request: Request) -> Any:
    return await _call(_workflow(request).get(decision_id))


@router.post("/{decision_id}/accept")
async def accept(decision_id: UUID, body: AcceptBody, request: Request) -> Any:
    return await _call(
        _workflow(request).accept(
            decision_id,
            expected_version=body.expected_version,
            actor=body.actor,
            rationale=body.rationale,
            reference=body.reference,
            expected_package_path=body.expected_package_path,
        )
    )


@router.post("/{decision_id}/reject")
async def reject(decision_id: UUID, body: RejectBody, request: Request) -> Any:
    return await _call(
        _workflow(request).reject(
            decision_id,
            expected_version=body.expected_version,
            actor=body.actor,
            reason=body.reason,
            reference=body.reference,
        )
    )


@router.post("/{decision_id}/revoke")
async def revoke(decision_id: UUID, body: RevokeBody, request: Request) -> Any:
    return await _call(
        _workflow(request).revoke(
            decision_id,
            expected_version=body.expected_version,
            actor=body.actor,
            reason=body.reason,
            reference=body.reference,
        )
    )


@router.post("/{decision_id}/replace", status_code=201)
async def replace(decision_id: UUID, body: ReplaceBody, request: Request) -> Any:
    return await _call(
        _workflow(request).replace_new(
            decision_id,
            repository_id=body.repository_id,
            title=body.title,
            context=body.context,
            decision=body.decision,
            proposed_by=body.proposed_by,
            expected_version=body.expected_version,
            actor=body.actor,
            rationale=body.rationale,
            reason=body.reason,
            reference=body.reference,
            expected_package_path=body.expected_package_path,
        )
    )
