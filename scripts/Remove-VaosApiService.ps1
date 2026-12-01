[CmdletBinding(SupportsShouldProcess=$true, ConfirmImpact='High')]
param()
$ErrorActionPreference = 'Stop'
$principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) { throw 'Run this script from elevated PowerShell.' }
$service = Get-Service -Name 'VAOSApi' -ErrorAction SilentlyContinue
if ($service) {
    if ($service.Status -ne 'Stopped') { Stop-Service -Name 'VAOSApi' -Force }
    if ($PSCmdlet.ShouldProcess('VAOSApi', 'Delete Windows service registration')) {
        & sc.exe delete VAOSApi | Out-Host
        if ($LASTEXITCODE -ne 0) { throw 'Service deletion failed.' }
    }
}
Write-Host 'Service registration removed.'
Write-Host 'Credential and log files were retained. Remove them separately after review.'
