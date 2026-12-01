# ADR 0007: Protected API Credential File

- Status: Accepted
- Date: 2026-12-01
- Decision owners: VAOS-Core maintainers

## Context

Inline environment credentials are suitable for a process secret store. Local Windows deployments also need a protected file source that supports token rotation and revocation without an API restart.

## Decision

1. The API accepts exactly one credential source: VAOS_API_CREDENTIALS or VAOS_API_CREDENTIALS_FILE.
2. The file source contains the same JSON credential array as the inline source.
3. The file is read and validated on each authenticated request.
4. On POSIX, the file must be a regular, non-symlink file and must not grant group or other permissions.
5. On Windows, operators use the supplied ACL script to restrict a dedicated secret directory and the credential file to the service identity and SYSTEM.
6. An empty array in a protected file is valid. All bearer requests then fail with HTTP 401. This permits emergency revocation of all credentials without changing API configuration.
7. Credential changes must use atomic replacement in the same directory. The replacement file must retain the protected ACL.
8. The API does not create, print, or persist production tokens. Operators own generation, backup, rotation, and revocation.
9. If both credential sources are set, or neither source is set, the API fails closed.

## Consequences

- File-backed rotation and revocation take effect on the next authenticated request.
- The API does not need a restart for file-backed changes.
- Windows deployment must use the actual service identity. The repository does not assume or configure that identity.
- The ACL script must be applied only to a dedicated secret directory.
- A dedicated credential-management service and managed secret vault integration remain future work.
