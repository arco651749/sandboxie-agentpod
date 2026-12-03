param(
    [switch]$Restore,
    [string]$InstallDir = "C:\Program Files\Sandboxie-Plus",
    [string]$BuiltDll = "D:\AntiGravity\sandboxie-plus\Sandboxie\Bin\x64\SbieRelease\SbieDll.dll",
    [string]$IniPath = "C:\Windows\Sandboxie.ini",
    [string]$Pod1Rect = "2029,-920,1280,720",
    [string]$Pod2Rect = "3309,-920,1280,720"
)

$ErrorActionPreference = "Stop"

# Auto-elevate with UAC if not Administrator
$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $isAdmin) {
    $argList = @(
        "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", "`"$PSCommandPath`"",
        "-InstallDir", "`"$InstallDir`"",
        "-BuiltDll", "`"$BuiltDll`"",
        "-IniPath", "`"$IniPath`"",
        "-Pod1Rect", "`"$Pod1Rect`"",
        "-Pod2Rect", "`"$Pod2Rect`""
    )
    if ($Restore) { $argList += "-Restore" }
    Write-Host "Requesting Administrator elevation via UAC..."
    $proc = Start-Process powershell.exe -Verb RunAs -ArgumentList $argList -Wait -PassThru
    exit $proc.ExitCode
}

$targetDll = Join-Path $InstallDir "SbieDll.dll"
$backupDll = Join-Path $InstallDir "SbieDll.dll.orig"
$startExe  = Join-Path $InstallDir "Start.exe"

Write-Host "[1/4] Stopping running sandboxed processes & SbieSvc..."
if (Test-Path $startExe) {
    & $startExe /terminate_all 2>$null
}
Stop-Process -Name "SandMan" -Force -ErrorAction SilentlyContinue
Stop-Service -Name "SbieSvc" -Force -ErrorAction SilentlyContinue
Start-Sleep -Milliseconds 600

if ($Restore) {
    if (-not (Test-Path $backupDll)) {
        throw "Backup file not found: $backupDll"
    }
    try {
        Copy-Item -Path $backupDll -Destination $targetDll -Force -ErrorAction Stop
    } catch {
        $staleName = "SbieDll.dll.stale.$(Get-Date -Format 'yyyyMMddHHmmss')"
        Rename-Item -Path $targetDll -NewName $staleName -Force
        Copy-Item -Path $backupDll -Destination $targetDll -Force
    }
    Write-Host "[OK] Restored original SbieDll.dll from $backupDll"
} else {
    if (-not (Test-Path $BuiltDll)) {
        throw "Built DLL not found: $BuiltDll"
    }
    if (-not (Test-Path $backupDll)) {
        Copy-Item -Path $targetDll -Destination $backupDll -Force
        Write-Host "[2/4] Backed up original SbieDll.dll -> $backupDll"
    } else {
        Write-Host "[2/4] Original backup already exists at $backupDll"
    }

    try {
        Copy-Item -Path $BuiltDll -Destination $targetDll -Force -ErrorAction Stop
    } catch {
        $staleName = "SbieDll.dll.stale.$(Get-Date -Format 'yyyyMMddHHmmss')"
        Write-Host "[INFO] $targetDll is locked by a process; renaming to $staleName and copying fresh DLL..."
        Rename-Item -Path $targetDll -NewName $staleName -Force
        Copy-Item -Path $BuiltDll -Destination $targetDll -Force
    }
    Write-Host "[3/4] Deployed AgentPod SbieDll.dll -> $targetDll"

    # Ensure [AgentPod_1] and [AgentPod_2] sections exist in Sandboxie.ini
    $iniContent = Get-Content -Path $IniPath -Raw -Encoding Unicode
    $iniContent = [regex]::Replace($iniContent, "(?ms)\r?\n\[AgentPod_1\].*?(?=\r?\n\[|\z)", "")
    $iniContent = [regex]::Replace($iniContent, "(?ms)\r?\n\[AgentPod_2\].*?(?=\r?\n\[|\z)", "")

    $podSections = @"

[AgentPod_1]
Enabled=y
ConfigLevel=10
AgentPod=y
AgentPodRect=$Pod1Rect
OpenIpcPath=*\BaseNamedObjects*\SbieAgentPod_AgentPod_1
Template=AutoRecoverIgnore
Template=LingerPrograms
Template=SkipHook

[AgentPod_2]
Enabled=y
ConfigLevel=10
AgentPod=y
AgentPodRect=$Pod2Rect
OpenIpcPath=*\BaseNamedObjects*\SbieAgentPod_AgentPod_2
Template=AutoRecoverIgnore
Template=LingerPrograms
Template=SkipHook
"@
    Set-Content -Path $IniPath -Value ($iniContent.TrimEnd() + "`r`n" + $podSections.TrimStart()) -Encoding Unicode
    Write-Host "[3/4] Updated $IniPath with [AgentPod_1] ($Pod1Rect) and [AgentPod_2] ($Pod2Rect)"
}

Write-Host "[4/4] Starting SbieSvc and reloading configuration..."
Start-Service -Name "SbieSvc"
Start-Sleep -Milliseconds 800
if (Test-Path $startExe) {
    & $startExe /reload
}
Write-Host "[DONE] SbieSvc is $((Get-Service SbieSvc).Status)"
