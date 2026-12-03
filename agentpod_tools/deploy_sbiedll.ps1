param(
    [switch]$Restore,
    [string]$InstallDir = "C:\Program Files\Sandboxie-Plus",
    [string]$BuiltDll = "D:\AntiGravity\sandboxie-plus\Sandboxie\Bin\x64\SbieRelease\SbieDll.dll",
    [string]$IniPath = "C:\Windows\Sandboxie.ini",
    [string]$WorkRoot = "D:\AgentPod_Work",
    [int]$PodCount = 8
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
        "-WorkRoot", "`"$WorkRoot`"",
        "-PodCount", "$PodCount"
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

    # Provision [AgentPod_1] .. [AgentPod_$PodCount] pool sections in Sandboxie.ini
    # Detect existing file encoding (UTF-16LE BOM vs UTF-8) and back up Sandboxie.ini before modifying.
    Copy-Item -Path $IniPath -Destination "$IniPath.bak" -Force
    $rawBytes = [System.IO.File]::ReadAllBytes($IniPath)
    $isUtf16Le = ($rawBytes.Length -ge 2 -and $rawBytes[0] -eq 0xFF -and $rawBytes[1] -eq 0xFE)
    $iniEncoding = if ($isUtf16Le) { [System.Text.Encoding]::Unicode } else { New-Object System.Text.UTF8Encoding($false) }
    $iniContent = $iniEncoding.GetString($rawBytes)
    if ($iniContent.Length -gt 0 -and [int]$iniContent[0] -eq 0xFEFF) {
        $iniContent = $iniContent.Substring(1)
    }
    $iniContent = [regex]::Replace($iniContent, "(?ms)(?:^|\r?\n)\[AgentPod_\d+\][^\r\n]*(?:\r?\n(?!\[)[^\r\n]*)*", "")

    $sb = New-Object System.Text.StringBuilder
    for ($i = 1; $i -le $PodCount; $i++) {
        $box = "AgentPod_$i"
        $podWorkDir = Join-Path $WorkRoot $box
        if (-not (Test-Path $podWorkDir)) {
            New-Item -ItemType Directory -Path $podWorkDir -Force | Out-Null
        }
        [void]$sb.AppendLine("")
        [void]$sb.AppendLine("[$box]")
        [void]$sb.AppendLine("Enabled=y")
        [void]$sb.AppendLine("ConfigLevel=10")
        [void]$sb.AppendLine("AgentPod=y")
        [void]$sb.AppendLine("OpenClipboard=n")
        [void]$sb.AppendLine("HideMessage=2189")
        [void]$sb.AppendLine("OpenFilePath=$podWorkDir\*")
        [void]$sb.AppendLine("OpenIpcPath=*\BaseNamedObjects*\SbieAgentPod_$box")
        [void]$sb.AppendLine("Template=AutoRecoverIgnore")
        [void]$sb.AppendLine("Template=LingerPrograms")
        [void]$sb.AppendLine("Template=SkipHook")
    }
    $finalIni = $iniContent.TrimEnd() + "`r`n" + $sb.ToString().TrimStart()
    [System.IO.File]::WriteAllText($IniPath, $finalIni, $iniEncoding)
    Write-Host "[3/4] Provisioned $PodCount AgentPod boxes (AgentPod_1..AgentPod_$PodCount) with OpenClipboard=n & OpenFilePath=$WorkRoot\<Box>\*"
}

Write-Host "[4/4] Starting SbieSvc and reloading configuration..."
Start-Service -Name "SbieSvc"
Start-Sleep -Milliseconds 800
if (Test-Path $startExe) {
    & $startExe /reload
}
Write-Host "[DONE] SbieSvc is $((Get-Service SbieSvc).Status)"
