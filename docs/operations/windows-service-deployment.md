# Windows Service Deployment

## Service model

VAOS runs as the `VAOSApi` Windows service. The service uses the virtual account `NT SERVICE\VAOSApi`, listens on loopback `127.0.0.1:8000`, and starts automatically after Windows starts. It uses the project virtual environment.

The installer grants the service account read access to project code, configuration, and Python dependencies. It grants modify access to the SQLite data directory, credential directory, and log directory.

## Install

Run elevated PowerShell from the repository root:

    .\scripts\Install-VaosApiService.ps1

The installer creates an empty credential file (`[]`). It does not generate an API token. Until an operator adds a credential, authenticated API routes reject requests. The public `/health` endpoint is available for a process-liveness check.

The default credential file is `%ProgramData%\VAOS\secrets\api-credentials.json`. The installer applies a protected ACL for the service virtual account and SYSTEM.

## Verify

    Get-Service VAOSApi
    Invoke-RestMethod http://127.0.0.1:8000/health
    Get-CimInstance Win32_Service -Filter "Name='VAOSApi'" | Select-Object Name,StartName,State
    Get-Content "$env:ProgramData\VAOS\logs\api-service.log" -Tail 50

Confirm that `StartName` is `NT SERVICE\VAOSApi` and port 8000 is bound to loopback only.

## Configure credentials

Generate a random token outside the command line. Add its credential record to the protected JSON file. Keep the existing ACL. Use an atomic replacement in the same directory. Verify the new token, then remove any retired token. Do not put tokens in this repository, YAML, logs, or shell history.

## Stop and remove

    Stop-Service VAOSApi

To remove only the service registration, run elevated PowerShell:

    .\scripts\Remove-VaosApiService.ps1 -Confirm:$false

The removal script retains credential and log files. Review and remove them separately.

## Operational notes

- The service binds to loopback. Do not expose port 8000 directly to a network. Use a separately managed reverse proxy and TLS policy if remote access is required.
- Service logs rotate at 10 MiB with five backups.
- The service account has read/traverse access to the credential directory only. BUILTIN\Administrators and SYSTEM have full control. Perform credential rotation from an elevated operator account.
- Installation requires an elevated PowerShell session. The current Local Commander session is not elevated. An administrator must run the installer on the project computer.
