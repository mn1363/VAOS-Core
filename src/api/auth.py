"""Identity and role-based access control for the HTTP API."""

from __future__ import annotations

import hmac
import json
import logging
import os
import stat
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any
from uuid import UUID

from fastapi import Depends, Header, HTTPException

_ALLOWED_ROLES = frozenset({"reader", "proposer", "reviewer", "admin"})
_LOGGER = logging.getLogger("src.api.security")


@dataclass(frozen=True, slots=True)
class Principal:
    subject: str
    roles: frozenset[str]
    repositories: frozenset[str]


def _credentials() -> list[dict[str, Any]]:
    inline = os.environ.get("VAOS_API_CREDENTIALS", "").strip()
    credentials_file = os.environ.get("VAOS_API_CREDENTIALS_FILE", "").strip()
    if bool(inline) == bool(credentials_file):
        configured = bool(inline or credentials_file)
        code = "api_auth_configuration_invalid" if configured else "api_auth_not_configured"
        message = (
            "Configure exactly one credential source"
            if configured
            else "API credentials are not configured"
        )
        raise HTTPException(503, detail={"code": code, "message": message})
    try:
        raw = inline
        if credentials_file:
            path = Path(credentials_file)
            if path.is_symlink() or not path.is_file():
                raise ValueError("Credential file must be a regular, non-symlink file")
            if os.name != "nt" and stat.S_IMODE(path.stat().st_mode) & 0o077:
                raise ValueError("Credential file permissions must not grant group or other access")
            raw = path.read_text(encoding="utf-8")
        records = json.loads(raw)
        if not isinstance(records, list) or (not records and not credentials_file):
            raise ValueError
        seen: set[str] = set()
        for item in records:
            if not isinstance(item, dict):
                raise TypeError
            token, subject, roles = item.get("token"), item.get("subject"), item.get("roles")
            repositories = item.get("repositories")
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
                or not isinstance(repositories, list)
                or not repositories
                or ("*" in repositories and "admin" not in roles)
                or len(set(repositories)) != len(repositories)
                or any(
                    not isinstance(repository, str)
                    or (repository != "*" and not _is_uuid(repository))
                    for repository in repositories
                )
            ):
                raise ValueError
            seen.add(token)
        return records
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError, TypeError) as exc:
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
        _LOGGER.warning(
            "api_authentication_failed", extra={"security_event": "authentication_failed"}
        )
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
        _LOGGER.warning(
            "api_authentication_failed", extra={"security_event": "authentication_failed"}
        )
        raise HTTPException(
            401,
            detail={"code": "unauthorized", "message": "A valid bearer token is required"},
            headers={"WWW-Authenticate": "Bearer"},
        )
    principal = Principal(
        subject=matched["subject"],
        roles=frozenset(matched["roles"]),
        repositories=frozenset(
            "*" if item == "*" else str(UUID(item)) for item in matched["repositories"]
        ),
    )
    _LOGGER.info(
        "api_authentication_succeeded",
        extra={"security_event": "authentication_succeeded", "subject": principal.subject},
    )
    return principal


def _is_uuid(value: str) -> bool:
    try:
        UUID(value)
    except ValueError:
        return False
    return True


def require_repository_access(principal: Principal, repository_id: UUID) -> None:
    if "*" not in principal.repositories and str(repository_id) not in principal.repositories:
        _LOGGER.warning(
            "api_repository_access_denied",
            extra={
                "security_event": "repository_access_denied",
                "subject": principal.subject,
                "repository_id": str(repository_id),
            },
        )
        raise HTTPException(
            403,
            detail={
                "code": "repository_access_denied",
                "message": "Repository access is not granted",
            },
        )
    _LOGGER.info(
        "api_repository_access_granted",
        extra={
            "security_event": "repository_access_granted",
            "subject": principal.subject,
            "repository_id": str(repository_id),
        },
    )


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
