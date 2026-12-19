"""Identity and role-based access control for the HTTP API."""

from __future__ import annotations

import hmac
import json
import logging
import os
import stat
import threading
import time
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any
from uuid import UUID

from fastapi import Depends, Header, HTTPException, Request

_ALLOWED_ROLES = frozenset({"reader", "proposer", "reviewer", "admin"})
_LOGGER = logging.getLogger("src.api.security")
_AUTH_FAILURE_LIMIT = 5
_AUTH_FAILURE_WINDOW_SECONDS = 60.0
_AUTH_FAILURE_MAX_CLIENTS = 4096
_AUTH_FAILURES: dict[str, deque[float]] = {}
_AUTH_FAILURES_LOCK = threading.Lock()


def _validate_windows_credential_acl(path: Path) -> None:
    """Require a protected Windows DACL for SYSTEM, Administrators and the VAOS service."""
    try:
        import win32security  # type: ignore[import-untyped]
    except ImportError as exc:
        raise ValueError("Windows ACL validation requires pywin32") from exc

    descriptor = win32security.GetFileSecurity(
        str(path),
        win32security.OWNER_SECURITY_INFORMATION | win32security.DACL_SECURITY_INFORMATION,
    )
    if not descriptor.GetSecurityDescriptorControl()[0] & win32security.SE_DACL_PROTECTED:
        raise ValueError("Credential file DACL must not inherit permissions")

    system_sid, _, _ = win32security.LookupAccountName(None, "NT AUTHORITY\\SYSTEM")
    administrators_sid, _, _ = win32security.LookupAccountName(None, "BUILTIN\\Administrators")
    service_sid, _, _ = win32security.LookupAccountName(None, "NT SERVICE\\VAOSApi")
    allowed_owners = (system_sid, administrators_sid)
    if descriptor.GetSecurityDescriptorOwner() not in allowed_owners:
        raise ValueError("Credential file owner must be SYSTEM or Administrators")

    dacl = descriptor.GetSecurityDescriptorDacl()
    if dacl is None:
        raise ValueError("Credential file must have an explicit DACL")

    allowed_service_mask = 0x00120089  # FILE_GENERIC_READ | SYNCHRONIZE
    for index in range(dacl.GetAceCount()):
        ace_header, access_mask, sid = dacl.GetAce(index)
        ace_type, ace_flags = ace_header
        if ace_type != win32security.ACCESS_ALLOWED_ACE_TYPE:
            raise ValueError("Credential file DACL contains an unsupported access entry")
        if ace_flags & win32security.INHERITED_ACE:
            raise ValueError("Credential file DACL must not contain inherited entries")
        if sid in allowed_owners:
            continue
        if sid == service_sid and access_mask & ~allowed_service_mask == 0:
            continue
        raise ValueError("Credential file grants access to an unapproved Windows principal")


def _prune_auth_failures(now: float) -> None:
    expired = [
        client_key
        for client_key, failures in _AUTH_FAILURES.items()
        if not failures or now - failures[-1] >= _AUTH_FAILURE_WINDOW_SECONDS
    ]
    for client_key in expired:
        _AUTH_FAILURES.pop(client_key, None)


def _check_auth_rate_limit(client_key: str) -> None:
    now = time.monotonic()
    with _AUTH_FAILURES_LOCK:
        _prune_auth_failures(now)
        failures = _AUTH_FAILURES.get(client_key)
        if failures is None:
            return
        while failures and now - failures[0] >= _AUTH_FAILURE_WINDOW_SECONDS:
            failures.popleft()
        if len(failures) >= _AUTH_FAILURE_LIMIT:
            raise HTTPException(
                429,
                detail={"code": "too_many_authentication_attempts", "message": "Too many failed authentication attempts"},
                headers={"Retry-After": str(max(1, int(_AUTH_FAILURE_WINDOW_SECONDS - (now - failures[0]))))},
            )


def _record_auth_failure(client_key: str) -> None:
    now = time.monotonic()
    with _AUTH_FAILURES_LOCK:
        _prune_auth_failures(now)
        failures = _AUTH_FAILURES.get(client_key)
        if failures is None:
            if len(_AUTH_FAILURES) >= _AUTH_FAILURE_MAX_CLIENTS:
                _AUTH_FAILURES.pop(next(iter(_AUTH_FAILURES)))
            failures = deque()
            _AUTH_FAILURES[client_key] = failures
        while failures and now - failures[0] >= _AUTH_FAILURE_WINDOW_SECONDS:
            failures.popleft()
        failures.append(now)


def _clear_auth_failures(client_key: str) -> None:
    with _AUTH_FAILURES_LOCK:
        _AUTH_FAILURES.pop(client_key, None)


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
            if os.name == "nt":
                _validate_windows_credential_acl(path)
            elif stat.S_IMODE(path.stat().st_mode) & 0o077:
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


async def authenticate(
    authorization: Annotated[str | None, Header()] = None,
    request: Request = None,  # type: ignore[assignment]
) -> Principal:
    records = _credentials()
    client_key = request.client.host if request and request.client else "unknown"
    _check_auth_rate_limit(client_key)
    scheme, _, supplied = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not supplied or supplied.strip() != supplied:
        _record_auth_failure(client_key)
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
        _record_auth_failure(client_key)
        _LOGGER.warning(
            "api_authentication_failed", extra={"security_event": "authentication_failed"}
        )
        raise HTTPException(
            401,
            detail={"code": "unauthorized", "message": "A valid bearer token is required"},
            headers={"WWW-Authenticate": "Bearer"},
        )
    _clear_auth_failures(client_key)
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
