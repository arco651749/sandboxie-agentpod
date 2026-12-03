<#
.SYNOPSIS
    One-step build script for all AgentPod native C/C++ binaries:
      1. Sandboxie SbieDll.dll (x64 + Win32 SbieRelease) with AgentPod ABI v2 hooks
      2. agentpod/native/agentpod_dxgi.dll (DXGI Desktop Duplication + WIC JPEG)
      3. agentpod/native/agentpod_uia.dll  (Native CUIAutomation8 + CacheRequest)

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File agentpod_tools\build_all.ps1
    powershell -ExecutionPolicy Bypass -File agentpod_tools\build_all.ps1 -SkipSbieDll
#>
[CmdletBinding()]
param(
    [switch]$SkipSbieDll,
    [switch]$SkipNative
)

$ErrorActionPreference = "Stop"

$repoRoot = Split-Path -Parent $PSScriptRoot
$vswhere = Join-Path ${env:ProgramFiles(x86)} "Microsoft Visual Studio\Installer\vswhere.exe"

function Find-MSBuild {
    if (Test-Path $vswhere) {
        $found = & $vswhere -latest -products * -requires Microsoft.Component.MSBuild -find "MSBuild\**\Bin\MSBuild.exe" | Select-Object -First 1
        if ($found -and (Test-Path $found)) {
            return $found
        }
    }
    $cmd = Get-Command msbuild.exe -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    throw "MSBuild.exe not found. Install Visual Studio 2022 or VS 2022 Build Tools with C++ Desktop workload."
}

function Unlock-DllIfLocked([string]$dllPath) {
    if (-not (Test-Path $dllPath)) { return }
    try {
        $fs = [System.IO.File]::Open($dllPath, 'Open', 'ReadWrite', 'None')
        $fs.Close()
    } catch {
        $stale = "$dllPath.old.$(Get-Date -Format 'yyyyMMddHHmmss')"
        Write-Host "[INFO] $dllPath is in use; renaming to $stale before rebuild..." -ForegroundColor Yellow
        Rename-Item -Path $dllPath -NewName (Split-Path -Leaf $stale) -Force
    }
}

Write-Host "=== AgentPod Native Build All ===" -ForegroundColor Cyan
Write-Host "Repo Root: $repoRoot"

if (-not $SkipSbieDll) {
    $msbuild = Find-MSBuild
    $sboxProj = Join-Path $repoRoot "Sandboxie\core\dll\SboxDll.vcxproj"
    $slnDir = (Join-Path $repoRoot "Sandboxie") + "\"
    if (-not (Test-Path $sboxProj)) {
        throw "SboxDll.vcxproj not found at $sboxProj"
    }

    foreach ($plat in @("x64", "Win32")) {
        Write-Host "`n[Build] SbieDll.dll ($plat | SbieRelease)..." -ForegroundColor Cyan
        & $msbuild $sboxProj /p:Configuration=SbieRelease /p:Platform=$plat "/p:SolutionDir=$slnDir" /m /v:minimal
        if ($LASTEXITCODE -ne 0) {
            throw "MSBuild failed for SbieDll ($plat) with exit code $LASTEXITCODE"
        }
    }
}

if (-not $SkipNative) {
    $dxgiDll = Join-Path $repoRoot "agentpod\native\agentpod_dxgi.dll"
    $uiaDll  = Join-Path $repoRoot "agentpod\native\agentpod_uia.dll"

    Write-Host "`n[Build] agentpod_dxgi.dll..." -ForegroundColor Cyan
    Unlock-DllIfLocked $dxgiDll
    & cmd.exe /c "`"$repoRoot\agentpod_tools\build_dxgi.cmd`""
    if ($LASTEXITCODE -ne 0) {
        throw "build_dxgi.cmd failed with exit code $LASTEXITCODE"
    }

    Write-Host "`n[Build] agentpod_uia.dll..." -ForegroundColor Cyan
    Unlock-DllIfLocked $uiaDll
    & cmd.exe /c "`"$repoRoot\agentpod_tools\build_uia.cmd`""
    if ($LASTEXITCODE -ne 0) {
        throw "build_uia.cmd failed with exit code $LASTEXITCODE"
    }
}

Write-Host "`n=== Build Artifacts Summary ===" -ForegroundColor Green
$artifacts = @(
    (Join-Path $repoRoot "Sandboxie\Bin\x64\SbieRelease\SbieDll.dll"),
    (Join-Path $repoRoot "Sandboxie\Bin\Win32\SbieRelease\SbieDll.dll"),
    (Join-Path $repoRoot "agentpod\native\agentpod_dxgi.dll"),
    (Join-Path $repoRoot "agentpod\native\agentpod_uia.dll")
)
foreach ($a in $artifacts) {
    if (Test-Path $a) {
        $hash = (Get-FileHash -Algorithm SHA256 $a).Hash.Substring(0, 12)
        $sizeKB = [math]::Round((Get-Item $a).Length / 1KB, 1)
        Write-Host ("  [OK] {0,-45} {1,7} KB  SHA256={2}" -f $a.Replace($repoRoot + "\", ""), $sizeKB, $hash)
    } else {
        Write-Host ("  [--] {0,-45} (not built)" -f $a.Replace($repoRoot + "\", "")) -ForegroundColor DarkGray
    }
}

Write-Host "`nNext steps:" -ForegroundColor Yellow
Write-Host "  1. Deploy SbieDll.dll & Sandboxie.ini (Admin PowerShell):"
Write-Host "     powershell -ExecutionPolicy Bypass -File `"$repoRoot\agentpod_tools\deploy_sbiedll.ps1`" -PodCount 8" -ForegroundColor Cyan
Write-Host "  2. Install Antigravity Sidecar + MCP + Skill plugin:"
Write-Host "     powershell -ExecutionPolicy Bypass -File `"$repoRoot\agentpod_tools\install_plugin.ps1`"" -ForegroundColor Cyan
Write-Host "  3. Verify all 4 layers:"
Write-Host "     python.exe -X utf8 -m agentpod.cli doctor" -ForegroundColor Cyan
