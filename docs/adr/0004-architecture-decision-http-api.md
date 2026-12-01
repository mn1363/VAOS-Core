# ADR 0004: Secure HTTP API for Architecture Decisions

- Status: Accepted
- Date: 2026-12-01
- Decision owners: VAOS-Core maintainers

## Context

The architecture-decision domain, application service, workflow, durable outbox, and memory projection are implemented. The ASGI application currently exposes only `GET /health`. The API layer is an outer composition boundary: it may depend on `bootstrap`, `core`, and `runtime`, but it must not import domain, application, or storage internals.

The decision workflow can change the approved architecture memory. These operations are security-sensitive. The current repository does not define an authentication provider, user identity model, role model, or authorization policy. An unauthenticated write API would allow an arbitrary network caller to approve, reject, revoke, or replace architecture decisions.

## Decision

1. Keep `GET /health` public and limited to process liveness.
2. Require bearer-token authentication for every architecture-decision API route, including reads. Do not expose write operations until authentication is configured.
3. Read the expected bearer token from the process environment variable `VAOS_API_BEARER_TOKEN`. Never place the token in YAML, source control, logs, error responses, or test output.
4. If the token is absent or blank, fail closed: architecture-decision routes return `503 Service Unavailable` with a stable configuration error. If the supplied token is absent or invalid, return `401 Unauthorized`.
5. Do not infer the actor from the bearer token. Write requests must include an explicit `actor` and evidence `reference`; the workflow/domain validates provenance. A future identity provider can replace this transport-level actor assertion with a trusted principal.
6. Preserve domain and application ownership of lifecycle rules. HTTP handlers only validate transport input, call the workflow, and serialize results.
7. Construct the decision store, memory projector, outbox worker, and API workflow from one `StorageBundle` and one backing connection per ASGI lifespan. Do not open a second connection for API requests.
8. Keep the existing API dependency boundary. Add bootstrap factories and API transport modules; do not import storage or application modules from `src.api`.

## Initial HTTP contract

Base path: `/api/v1/architecture-decisions`.

| Method | Path | Purpose |
|---|---|---|
| POST | `/` | Create a proposal |
| GET | `/{decision_id}` | Retrieve one decision |
| GET | `/` | List decisions for a repository (`repository_id` query parameter) |
| POST | `/{decision_id}/accept` | Accept a proposal with expected version and package scope |
| POST | `/{decision_id}/reject` | Reject a proposal with expected version |
| POST | `/{decision_id}/revoke` | Revoke an accepted decision with expected version |
| POST | `/{decision_id}/replace` | Atomically replace an accepted decision |

All transition requests must carry `expected_version`, `actor`, and `reference`, plus the operation-specific rationale/reason. Acceptance and replacement must carry `expected_package_path`. The API must not provide a route that edits status or audit history directly.

## Error mapping

- `401`: missing or invalid bearer token.
- `404`: decision does not exist.
- `409`: lifecycle validation or optimistic-concurrency conflict.
- `422`: malformed request data, UUID, or required field.
- `503`: authentication is not configured.
- `500`: unexpected internal error; do not expose credentials, DSNs, or stack traces.

## Consequences

- Local development must configure `VAOS_API_BEARER_TOKEN` before it can use decision routes.
- Health checks remain usable without credentials.
- The first API implementation can use a single shared-secret bearer token. Role-based access, token rotation, identity-provider integration, and per-repository authorization remain future work.
- The API can be tested end-to-end with an injected workflow and a test-only token. Tests must verify that unauthenticated and unconfigured writes do not reach the workflow.
