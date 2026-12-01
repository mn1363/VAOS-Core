[CmdletBinding(SupportsShouldProcess = $true)]
param(
    [Parameter(Mandatory = $true)]
    [ValidateNotNullOrEmpty()]
    [string]$CredentialFile,

    [Parameter(Mandatory = $true)]
    [ValidateNotNullOrEmpty()]
    [string]$ServiceIdentity
)

$ErrorActionPreference = "Stop"
$resolvedFile = (Resolve-Path -LiteralPath $CredentialFile).Path
if (-not (Test-Path -LiteralPath $resolvedFile -PathType Leaf)) {
    throw "CredentialFile must identify an existing file."
}

$directory = Split-Path -Parent $resolvedFile
$directoryAclArgs = @(
    $directory,
    "/inheritance:r",
    "/grant:r",
    "$($ServiceIdentity):(OI)(CI)(RX)",
    "BUILTIN\Administrators:(OI)(CI)(F)",
    "SYSTEM:(OI)(CI)(F)"
)
$fileAclArgs = @(
    $resolvedFile,
    "/inheritance:r",
    "/grant:r",
    "$($ServiceIdentity):(R)",
    "BUILTIN\Administrators:(F)",
    "SYSTEM:(F)"
)

if ($PSCmdlet.ShouldProcess($directory, "Restrict dedicated secret directory ACL")) {
    & icacls.exe @directoryAclArgs
    if ($LASTEXITCODE -ne 0) {
        throw "icacls failed for the secret directory with exit code $LASTEXITCODE."
    }
    & icacls.exe @fileAclArgs
    if ($LASTEXITCODE -ne 0) {
        throw "icacls failed for the credential file with exit code $LASTEXITCODE."
    }
    & icacls.exe $directory
    & icacls.exe $resolvedFile
}
