[CmdletBinding()]
param(
    [string]$RepositoryPath = ''
)
$ErrorActionPreference = 'Stop'
if ([string]::IsNullOrWhiteSpace($RepositoryPath)) {
    $scriptDirectory = $PSScriptRoot
    if ([string]::IsNullOrWhiteSpace($scriptDirectory)) { $scriptDirectory = Split-Path -Parent $MyInvocation.MyCommand.Path }
    $RepositoryPath = Split-Path -Parent $scriptDirectory
}
$RepositoryPath = (Resolve-Path -LiteralPath $RepositoryPath).Path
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
$install = @"
import pathlib
import shutil
import sys
import win32api
import win32service
import win32serviceutil
import pywintypes
service_exe = pathlib.Path(sys.prefix) / 'pythonservice.exe'
if not service_exe.is_file():
    raise FileNotFoundError(f'pywin32 service host not found: {service_exe}')
# Keep a self-contained, read-only Python runtime beside the service host.
# Microsoft Store Python does not grant virtual service accounts access to
# its protected installation directory.
base = pathlib.Path(sys.base_prefix)
runtime = pathlib.Path(sys.prefix) / 'python-runtime'
for name in ('DLLs', 'Lib'):
    source, destination = base / name, runtime / name
    if destination.exists():
        shutil.rmtree(destination)
    shutil.copytree(source, destination)
for name in ('python3.dll', 'vcruntime140.dll', 'vcruntime140_1.dll'):
    source = base / name
    if source.is_file():
        shutil.copy2(source, pathlib.Path(sys.prefix) / name)
python_dll = pathlib.Path(win32api.GetModuleFileName(sys.dllhandle))
shutil.copy2(python_dll, service_exe.parent / python_dll.name)
shutil.copy2(pywintypes.__file__, service_exe.parent / pathlib.Path(pywintypes.__file__).name)
paths = [
    'python-runtime/DLLs', 'python-runtime/Lib', 'Lib',
    'Lib/site-packages', 'Lib/site-packages/win32', 'Lib/site-packages/win32/lib',
]
(pathlib.Path(sys.prefix) / 'python313._pth').write_text(
    '\n'.join(paths) + '\nimport site\n', encoding='utf-8'
)
win32serviceutil.LocatePythonServiceExe = lambda exeName=None: str(service_exe)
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
& icacls.exe $RepositoryPath /grant "$($serviceIdentity):(RX)" | Out-Host
if ($LASTEXITCODE -ne 0) { throw 'Could not grant repository traversal.' }
foreach ($path in @((Join-Path $RepositoryPath 'src'), (Join-Path $RepositoryPath 'configs'), (Join-Path $RepositoryPath '.venv'))) {
    if (-not (Test-Path -LiteralPath $path -PathType Container)) { throw "Required directory missing: $path" }
    & icacls.exe $path /grant "$($serviceIdentity):(OI)(CI)(RX)" /T /C | Out-Host
    if ($LASTEXITCODE -ne 0) { throw "Could not grant read access to $path" }
}
foreach ($path in @((Join-Path $RepositoryPath 'data'), $logDirectory)) {
    New-Item -ItemType Directory -Force -Path $path | Out-Null
    & icacls.exe $path /inheritance:r /grant:r "$($serviceIdentity):(OI)(CI)(M)" 'BUILTIN\Administrators:(OI)(CI)(F)' 'SYSTEM:(OI)(CI)(F)' | Out-Host
    if ($LASTEXITCODE -ne 0) { throw "Could not secure writable directory $path" }
    # Apply explicit ACEs to existing files. Removing inherited ACLs from a
    # file without adding direct ACEs can make the database/log unreadable.
    Get-ChildItem -LiteralPath $path -File -Recurse -Force | ForEach-Object {
        & icacls.exe $_.FullName /inheritance:r /grant:r "$($serviceIdentity):(M)" 'BUILTIN\Administrators:(F)' 'SYSTEM:(F)' | Out-Host
        if ($LASTEXITCODE -ne 0) { throw "Could not secure file $($_.FullName)" }
    }
}
& $protectScript -CredentialFile $CredentialFile -ServiceIdentity $serviceIdentity
if ($LASTEXITCODE -ne 0) { throw 'Credential-file ACL protection failed.' }
Write-Host "Installed $serviceName under $serviceIdentity."
Write-Host "Credential file: $CredentialFile (empty list; no token was generated)."
Start-Service -Name $serviceName
(Get-Service -Name $serviceName).WaitForStatus('Running', [TimeSpan]::FromSeconds(30))
Write-Host 'Service state:' (Get-Service -Name $serviceName).Status
$health = Invoke-RestMethod -Uri 'http://127.0.0.1:8000/health' -TimeoutSec 10
if ($health.status -ne 'healthy') { throw 'VAOS API health check failed after installation.' }
Write-Host 'Health check: healthy'
