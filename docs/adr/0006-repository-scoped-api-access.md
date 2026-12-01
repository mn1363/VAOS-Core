# ADR 0006: Repository-Scoped API Access

- Status: Accepted
- Date: 2026-12-01
- Decision owners: VAOS-Core maintainers

## Context

Global roles alone do not prevent a user from reading or changing decisions in an unrelated repository. API credentials therefore need an explicit repository scope.

## Decision

1. Every credential record must include a non-empty repositories array.
2. Each item must be a UUID string, or the wildcard *.
3. The wildcard is valid only when the credential has the admin role.
4. Proposal and list operations check the requested repository.
5. Read and lifecycle transition operations load the decision and check its repository before returning or changing it.
6. Replacement checks access to both the existing decision repository and the requested replacement repository.
7. Missing decisions return HTTP 404. Insufficient repository scope returns HTTP 403.
8. The API logs authentication and repository access outcomes. It never logs bearer tokens.
9. Credential removal revokes the token after the running process receives the updated environment value. Restarting the service is the normal operational method.

## Example

    [
      {
        "token": "REPLACE_WITH_A_RANDOM_SECRET_OF_AT_LEAST_32_CHARACTERS",
        "subject": "repository-reader",
        "roles": ["reader"],
        "repositories": ["00000000-0000-0000-0000-000000000001"]
      },
      {
        "token": "REPLACE_WITH_AN_ADMIN_SECRET_OF_AT_LEAST_32_CHARACTERS",
        "subject": "system-admin",
        "roles": ["admin"],
        "repositories": ["*"]
      }
    ]

## Consequences

- Existing credentials must add repository scopes before they can authenticate.
- A credential with no repository scope is invalid and fails closed.
- The wildcard is restricted to administrators.
- Security logs require protected storage and a defined retention policy.
- Token revocation requires the operator to update the running process environment. A dedicated credential-management service remains future work.
