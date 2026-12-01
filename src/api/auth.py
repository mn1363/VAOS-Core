"""Identity and role-based access control for the HTTP API."""

from __future__ import annotations

import hmac
import json
import os
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Annotated, Any

from fastapi import Depends, Header, HTTPException

_ALLOWED_ROLES = frozenset({"reader", "proposer", "reviewer", "admin"})


@dataclass(frozen=True, slots=True)
class Principal:
    subject: str
    roles: frozenset[str]


def _credentials() -> list[dict[str, Any]]:
    raw = os.environ.get("VAOS_API_CREDENTIALS", "").strip()
    if not raw:
        raise HTTPException(
            503,
            detail={
                "code": "api_auth_not_configured",
                "message": "API credentials are not configured",
            },
        )
    try:
        records = json.loads(raw)
        if not isinstance(records, list) or not records:
            raise ValueError
        seen: set[str] = set()
        for item in records:
            if not isinstance(item, dict):
                raise TypeError
            token, subject, roles = item.get("token"), item.get("subject"), item.get("roles")
            if (
                not isinstance(token, str)
                or len(token) < 32
                or not token.isascii()
                or token in seen
                or not isinstance(subject, str)
                or not subject.strip()
                or not isinstance(roles, list)
                or not roles
                or any(not isinstance(role, str) or role not in _ALLOWED_ROLES for role in roles)
            ):
                raise ValueError
            seen.add(token)
        return records
    except (json.JSONDecodeError, ValueError, TypeError) as exc:
        raise HTTPException(
            503,
            detail={
                "code": "api_auth_configuration_invalid",
                "message": "API credential configuration is invalid",
            },
        ) from exc


async def authenticate(authorization: Annotated[str | None, Header()] = None) -> Principal:
    records = _credentials()
    scheme, _, supplied = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not supplied or supplied.strip() != supplied:
        raise HTTPException(
            401,
            detail={"code": "unauthorized", "message": "A valid bearer token is required"},
            headers={"WWW-Authenticate": "Bearer"},
        )
    matched = None
    for item in records:
        if hmac.compare_digest(supplied, item["token"]):
            matched = item
    if matched is None:
        raise HTTPException(
            401,
            detail={"code": "unauthorized", "message": "A valid bearer token is required"},
            headers={"WWW-Authenticate": "Bearer"},
        )
    return Principal(subject=matched["subject"], roles=frozenset(matched["roles"]))


def require_roles(*required: str) -> Callable[..., Awaitable[Principal]]:
    async def dependency(principal: Annotated[Principal, Depends(authenticate)]) -> Principal:
        if not principal.roles.intersection((*required, "admin")):
            raise HTTPException(
                403,
                detail={
                    "code": "forbidden",
                    "message": "The authenticated identity lacks the required role",
                },
            )
        return principal

    return dependency
