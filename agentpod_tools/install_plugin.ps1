<#
.SYNOPSIS
    Installs (or updates) the AgentPod 3-in-1 Antigravity plugin (Sidecar + MCP + Skill)
    into the user's local Antigravity plugins directory without requiring Administrator rights.
#>
[CmdletBinding()]
param(
    [string]$TargetRoot = "$env:USERPROFILE\.gemini\config\plugins\antigravity-agentpod"
)

$ErrorActionPreference = "Stop"

$repoRoot = Split-Path -Parent $PSScriptRoot
$sourceDir = Join-Path $repoRoot "agentpod_plugin"

if (-not (Test-Path $sourceDir)) {
    throw "Source plugin directory not found: $sourceDir"
}

Write-Host "=== Installing Antigravity AgentPod Plugin ===" -ForegroundColor Cyan
Write-Host "Source : $sourceDir"
Write-Host "Target : $TargetRoot"

if (-not (Test-Path $TargetRoot)) {
    New-Item -ItemType Directory -Path $TargetRoot -Force | Out-Null
}

# Sync files cleanly while preserving any user-local state if needed
$null = robocopy $sourceDir $TargetRoot /MIR /NFL /NDL /NJH /NJS /NC /NS /NP
$rc = $LASTEXITCODE
if ($rc -ge 8) {
    throw "robocopy failed with exit code $rc"
}

# Verify key plugin files exist
$required = @(
    "plugin.json",
    "mcp_config.json",
    "assets\logo.svg",
    "skills\agentpod\SKILL.md",
    "sidecars\panel\package.json",
    "sidecars\panel\sidecar.json",
    "sidecars\panel\main.mjs",
    "sidecars\panel\index.html",
    "sidecars\panel\app.js",
    "sidecars\panel\annotator.js",
    "sidecars\panel\styles.css"
)

$missing = @()
foreach ($rel in $required) {
    $full = Join-Path $TargetRoot $rel
    if (-not (Test-Path $full)) {
        $missing += $rel
    }
}

if ($missing.Count -gt 0) {
    throw "Installation incomplete! Missing files: $($missing -join ', ')"
}

Write-Host "[OK] Installed all $($required.Count) plugin components to $TargetRoot" -ForegroundColor Green
Write-Host ""
Write-Host "Next steps in Antigravity:" -ForegroundColor Yellow
Write-Host "  1. Open Plugins Manager (or reload Antigravity window) and verify 'AgentPod' is enabled."
Write-Host "  2. Open the 'AgentPod' side pane to monitor Pods, take over control, or annotate screenshots."
Write-Host "  3. If you haven't applied OpenFilePath to Sandboxie.ini yet, run once in Admin PowerShell:"
Write-Host "     powershell -ExecutionPolicy Bypass -File `"$repoRoot\agentpod_tools\deploy_sbiedll.ps1`" -PodCount 8" -ForegroundColor Cyan
