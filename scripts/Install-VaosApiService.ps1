[CmdletBinding()]
param(
    [string]$RepositoryPath = (Split-Path -Parent $PSScriptRoot)
)
$ErrorActionPreference = 'Stop'
$serviceName = 'VAOSApi'
$serviceIdentity = "NT SERVICE\$serviceName"
$python = Join-Path $RepositoryPath '.venv\Scripts\python.exe'
$secretDirectory = Join-Path $env:ProgramData 'VAOS\secrets'
$CredentialFile = Join-Path $secretDirectory 'api-credentials.json'
$logDirectory = Join-Path $env:ProgramData 'VAOS\logs'
$protectScript = Join-Path $RepositoryPath 'scripts\Protect-VaosApiCredentials.ps1'
$principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) { throw 'Run this installer from elevated PowerShell.' }
if (-not (Test-Path -LiteralPath $python -PathType Leaf)) { throw "Python not found: $python" }
if (-not (Test-Path -LiteralPath $protectScript -PathType Leaf)) { throw "ACL script not found: $protectScript" }
if (Get-Service -Name $serviceName -ErrorAction SilentlyContinue) { throw "Service $serviceName already exists. Review it before retry." }
New-Item -ItemType Directory -Force -Path $secretDirectory, $logDirectory | Out-Null
if (-not (Test-Path -LiteralPath $CredentialFile)) { [IO.File]::WriteAllText($CredentialFile, '[]', [Text.UTF8Encoding]::new($false)) }
& icacls.exe $RepositoryPath /grant "$($serviceIdentity):(RX)" | Out-Host
if ($LASTEXITCODE -ne 0) { throw 'Could not grant repository traversal.' }
foreach ($path in @((Join-Path $RepositoryPath 'src'), (Join-Path $RepositoryPath 'configs'), (Join-Path $RepositoryPath '.venv'))) {
    if (-not (Test-Path -LiteralPath $path -PathType Container)) { throw "Required directory missing: $path" }
    & icacls.exe $path /grant "$($serviceIdentity):(OI)(CI)(RX)" /T /C | Out-Host
    if ($LASTEXITCODE -ne 0) { throw "Could not grant read access to $path" }
}
foreach ($path in @((Join-Path $RepositoryPath 'data'), $secretDirectory, $logDirectory)) {
    New-Item -ItemType Directory -Force -Path $path | Out-Null
    & icacls.exe $path /grant "$($serviceIdentity):(OI)(CI)(M)" /T /C | Out-Host
    if ($LASTEXITCODE -ne 0) { throw "Could not grant write access to $path" }
}
& $protectScript -CredentialFile $CredentialFile -ServiceIdentity $serviceIdentity
if ($LASTEXITCODE -ne 0) { throw 'Credential-file ACL protection failed.' }
$install = @"
import win32service
import win32serviceutil
win32serviceutil.InstallService(
    'src.api.windows_service.VaosApiService', 'VAOSApi', 'VAOS Core API',
    startType=win32service.SERVICE_AUTO_START,
    userName=r'NT SERVICE\VAOSApi', password=None,
    description='VAOS Core authenticated architecture decision API.', delayedstart=True,
)
"@
$install | & $python -
if ($LASTEXITCODE -ne 0) { throw 'Windows service registration failed.' }
& sc.exe sidtype $serviceName unrestricted | Out-Host
if ($LASTEXITCODE -ne 0) { throw 'Could not enable the service SID.' }
Write-Host "Installed $serviceName under $serviceIdentity."
Write-Host "Credential file: $CredentialFile (empty list; no token was generated)."
Start-Service -Name $serviceName
(Get-Service -Name $serviceName).WaitForStatus('Running', [TimeSpan]::FromSeconds(30))
Write-Host 'Service state:' (Get-Service -Name $serviceName).Status
