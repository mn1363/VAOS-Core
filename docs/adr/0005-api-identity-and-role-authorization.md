# ADR 0005: API Identity and Role-Based Authorization

- Status: Accepted
- Date: 2026-12-01
- Decision owners: VAOS-Core maintainers

## Context

ADR 0004 introduced one shared bearer secret and accepted caller-supplied actor names. This does not provide a reliable identity. Any caller with the shared token can claim to be any actor. The API also needs different permissions for read, proposal, and review operations.

## Decision

1. Replace `VAOS_API_BEARER_TOKEN` with `VAOS_API_CREDENTIALS`, a JSON array of credential records. Each record contains `token`, `subject`, `roles`, and `repositories`. The `repositories` list contains UUIDs that identify allowed repositories. The wildcard `*` grants access to all repositories and is valid only for a credential with the `admin` role.
2. Require each token to contain at least 32 characters. Reject duplicate tokens, blank subjects, empty role lists, unknown roles, malformed JSON, and invalid credential sets. A protected file may contain an empty array after all credentials are revoked. Fail closed with HTTP 503 when configuration is absent or invalid.
3. Compare supplied tokens with configured tokens by using constant-time comparison. Never log tokens or include them in errors.
4. Resolve the audit actor from the matched server-side `subject`. Remove `actor` and `proposed_by` from request schemas. A caller cannot select its own audit identity.
5. Define roles: `reader` can list and retrieve decisions; `proposer` can create proposals; `reviewer` can accept, reject, revoke, and replace decisions; `admin` bypasses these role checks.
6. Require authentication on all decision routes. Keep `GET /health` public.
7. Keep identity and authorization in the API boundary. Domain and application services continue to enforce lifecycle rules.

Example configuration shape (use secret storage; do not commit real values):

```json
[
  {"token":"REPLACE_WITH_A_RANDOM_SECRET_OF_AT_LEAST_32_CHARACTERS","subject":"user-123","roles":["reader","proposer"],"repositories":["00000000-0000-0000-0000-000000000001"]},
  {"token":"REPLACE_WITH_ANOTHER_RANDOM_SECRET_OF_AT_LEAST_32_CHARACTERS","subject":"reviewer-456","roles":["reader","reviewer"],"repositories":["00000000-0000-0000-0000-000000000001"]}
]
```

## Consequences and limits

- Existing `VAOS_API_BEARER_TOKEN` configuration is no longer accepted. Operators must migrate to `VAOS_API_CREDENTIALS`.
- Credentials are loaded on each request. For file-backed credentials, atomic file replacement applies on the next request and supports immediate revocation. Inline environment credentials require the process environment to be updated.
- Repository access is scoped per credential. An external identity provider, short-lived tokens, rate limiting, and separation-of-duties rules remain future work.
- Credentials must be supplied through a protected secret manager, protected process environment, or a protected credential file. Do not store them in YAML or source control.
- This is a first-party credential registry, not OAuth2 or OpenID Connect.

## Supersession

This ADR supersedes the shared-token and caller-supplied-actor decisions in ADR 0004. The route contract and API/bootstrap boundary in ADR 0004 remain in force.



## Security event logging

The API emits structured log records for successful authentication, failed authentication, and repository access decisions. Records contain the subject and repository identifier where applicable. They do not contain bearer tokens. Deployments must route these logs to protected, access-controlled storage with an appropriate retention policy.
