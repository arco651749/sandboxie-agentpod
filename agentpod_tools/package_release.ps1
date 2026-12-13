<#
.SYNOPSIS
    Package AgentPod binary release archive (dist/AgentPod-v<Version>-win-x64.zip)
    for GitHub Releases without requiring end-users to install Visual Studio.

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File agentpod_tools\package_release.ps1 -Version 0.1.0-beta
#>
[CmdletBinding()]
param(
    [string]$Version = "0.1.0-beta",
    [string]$OutDir = ""
)

$ErrorActionPreference = "Stop"
$repoRoot = Split-Path -Parent $PSScriptRoot
if (-not $OutDir) {
    $OutDir = Join-Path $repoRoot "dist"
}

$requiredBinaries = @(
    "Sandboxie\Bin\x64\SbieRelease\SbieDll.dll",
    "Sandboxie\Bin\Win32\SbieRelease\SbieDll.dll",
    "agentpod\native\agentpod_dxgi.dll",
    "agentpod\native\agentpod_uia.dll"
)

foreach ($rel in $requiredBinaries) {
    $full = Join-Path $repoRoot $rel
    if (-not (Test-Path $full)) {
        throw "Missing required compiled binary: $full`nRun 'powershell -ExecutionPolicy Bypass -File agentpod_tools\build_all.ps1' first."
    }
}

New-Item -ItemType Directory -Path $OutDir -Force | Out-Null
$stageName = "AgentPod-v$Version-win-x64"
$stageDir = Join-Path $OutDir $stageName
$zipPath = Join-Path $OutDir "$stageName.zip"

if (Test-Path $stageDir) { Remove-Item $stageDir -Recurse -Force }
if (Test-Path $zipPath) { Remove-Item $zipPath -Force }
New-Item -ItemType Directory -Path $stageDir -Force | Out-Null

Write-Host "=== Packaging AgentPod Release v$Version ===" -ForegroundColor Cyan

# 1. Native binaries (keep exact relative paths expected by deploy_sbiedll.ps1 and agentpod)
foreach ($rel in $requiredBinaries) {
    $src = Join-Path $repoRoot $rel
    $dst = Join-Path $stageDir $rel
    New-Item -ItemType Directory -Path (Split-Path -Parent $dst) -Force | Out-Null
    Copy-Item -Path $src -Destination $dst -Force
}

# 2. Python Control Plane, Antigravity Plugin, and Setup Tools
$copyDirs = @(
    @{ Src = "agentpod"; Exclude = @("__pycache__", "*.pyc", "*.pyo", "agentpod_dxgi.dll.old.*", "agentpod_uia.dll.old.*") },
    @{ Src = "agentpod_plugin"; Exclude = @("node_modules", "__pycache__") },
    @{ Src = "agentpod_tools"; Exclude = @("__pycache__", "*.pyc") }
)

foreach ($item in $copyDirs) {
    $srcDir = Join-Path $repoRoot $item.Src
    $dstDir = Join-Path $stageDir $item.Src
    New-Item -ItemType Directory -Path $dstDir -Force | Out-Null
    $null = robocopy $srcDir $dstDir /E /XD __pycache__ node_modules .pytest_cache /XF *.pyc *.pyo *.old.* /NFL /NDL /NJH /NJS /NC /NS /NP
    if ($LASTEXITCODE -ge 8) {
        throw "robocopy failed for $($item.Src) with exit code $LASTEXITCODE"
    }
}

# 3. Root docs & licenses
$rootFiles = @("README.md", "AGENTPOD.md", "CHANGELOG.md", "LICENSE.Classic", "LICENSE.Plus")
foreach ($f in $rootFiles) {
    $src = Join-Path $repoRoot $f
    if (Test-Path $src) {
        Copy-Item -Path $src -Destination (Join-Path $stageDir $f) -Force
    }
}

# 4. Create ZIP archive
Compress-Archive -Path $stageDir -DestinationPath $zipPath -CompressionLevel Optimal
Remove-Item $stageDir -Recurse -Force

$zipSizeMB = [math]::Round((Get-Item $zipPath).Length / 1MB, 2)
$zipHash = (Get-FileHash -Algorithm SHA256 $zipPath).Hash

Write-Host "`n[OK] Release archive created: $zipPath ($zipSizeMB MB)" -ForegroundColor Green
Write-Host "ZIP SHA-256: $zipHash" -ForegroundColor Yellow
Write-Host "`nIncluded DLL SHA-256 checksums:" -ForegroundColor Cyan
foreach ($rel in $requiredBinaries) {
    $h = (Get-FileHash -Algorithm SHA256 (Join-Path $repoRoot $rel)).Hash
    Write-Host ("  {0,-45} {1}" -f $rel, $h)
}
