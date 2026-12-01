# API Credential Management

## Credential sources

The API supports exactly one source:

- VAOS_API_CREDENTIALS: inline JSON, intended for a process secret store.
- VAOS_API_CREDENTIALS_FILE: path to a protected UTF-8 JSON file.

If both are set, or neither is set, the API fails closed. The file is read on each authenticated request. A file update therefore takes effect on the next request without an API restart.

## File format

Each record contains token, subject, roles, and repositories.

    [
      {
        "token": "GENERATE_A_RANDOM_SECRET_WITH_AT_LEAST_32_ASCII_CHARACTERS",
        "subject": "service-reader",
        "roles": ["reader"],
        "repositories": ["00000000-0000-0000-0000-000000000001"]
      }
    ]

Use a cryptographically secure random generator to create each token. Do not use the example value. Do not put credentials in configs/config.yaml, source control, logs, command-line arguments, or tickets.

## Windows ACL

Run the following command from an elevated PowerShell session. Replace the file path and service identity with the actual deployment values:

    .\scripts\Protect-VaosApiCredentials.ps1 -CredentialFile 'C:\ProgramData\VAOS\secrets\api-credentials.json' -ServiceIdentity 'DOMAIN\vaos-service'

Use a dedicated secret directory. The script disables inherited ACL entries on that directory and the file. It grants read/traverse access to the service identity, full control to BUILTIN\Administrators and SYSTEM, and read access to the file for the service identity. The API service cannot change its own credential file. Confirm that the service runs as the identity supplied to the script. Do not use a guessed service identity.

Set VAOS_API_CREDENTIALS_FILE in the API process environment to the protected file path. Do not also set VAOS_API_CREDENTIALS.

## Rotation and revocation

1. Create a new token with a cryptographically secure random generator.
2. Add the new credential record to the protected JSON file.
3. Replace the file atomically. Keep the same protected ACL on the replacement file.
4. Verify access with the new token.
5. Remove the old credential record and replace the file atomically.
6. Verify that the old token receives HTTP 401.

For revocation, remove the matching record and replace the file. The API reads the file on the next request. No restart is required.

For atomic replacement, write a temporary file in the same directory, flush and close it, apply the protected ACL, then rename it over the active file. Never leave a temporary file with inherited broad permissions.

## Unix permissions

On POSIX systems, the credential file must not grant access to group or other users. Use mode 0600 and a service-owned parent directory.

## Operational limits

- The API does not store tokens in its database.
- The API does not generate or rotate tokens automatically.
- The deployment operator owns backup, ACL, rotation, and revocation. Run file rotation from an elevated operator account; do not grant the API service write access to its credential file.
- Security logs must go to protected storage.
- The Windows ACL script must be run with the actual service identity. It has not been applied to a live credential file in this repository because no production token or service identity has been supplied.
