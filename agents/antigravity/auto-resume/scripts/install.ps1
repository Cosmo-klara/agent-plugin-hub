param(
    [string]$TargetDir = (Join-Path $env:USERPROFILE ".gemini\config\plugins\auto-resume")
)

$ErrorActionPreference = "Stop"
$SourceDir = Split-Path -Parent $PSScriptRoot

Write-Host "Deploying Auto Resume plugin..." -ForegroundColor Cyan
Write-Host "  Source: $SourceDir"
Write-Host "  Target: $TargetDir"

New-Item -ItemType Directory -Force -Path $TargetDir | Out-Null

$includeFiles = @(
    "plugin.json",
    "hooks.json",
    "mcp_config.json",
    "README.md"
)

foreach ($f in $includeFiles) {
    $src = Join-Path $SourceDir $f
    if (Test-Path $src) {
        Copy-Item -Path $src -Destination (Join-Path $TargetDir $f) -Force
    }
}

$includeDirs = @(
    "assets",
    "core",
    "rules",
    "scripts",
    "server",
    "sidecars",
    "skills",
    "ui"
)

foreach ($d in $includeDirs) {
    $srcDir = Join-Path $SourceDir $d
    $dstDir = Join-Path $TargetDir $d
    if (Test-Path $srcDir) {
        New-Item -ItemType Directory -Force -Path $dstDir | Out-Null
        Get-ChildItem -Path $srcDir -Recurse | ForEach-Object {
            if ($_.FullName -match '\\__pycache__(\\|$)') { return }
            $rel = $_.FullName.Substring($srcDir.Length).TrimStart('\', '/')
            $targetPath = Join-Path $dstDir $rel
            if ($_.PSIsContainer) {
                New-Item -ItemType Directory -Force -Path $targetPath | Out-Null
            } else {
                $parent = Split-Path -Parent $targetPath
                if ($parent) { New-Item -ItemType Directory -Force -Path $parent | Out-Null }
                Copy-Item -Path $_.FullName -Destination $targetPath -Force
            }
        }
    }
}

# Remove install.ps1 from runtime plugin scripts dir (keep runtime tidy)
$deployedInstall = Join-Path $TargetDir "scripts\install.ps1"
if (Test-Path $deployedInstall) {
    Remove-Item -Path $deployedInstall -Force
}

Write-Host "Deployment complete -> $TargetDir" -ForegroundColor Green
Write-Host "Note: Because this plugin includes a background sidecar, enable 'auto-resume' in Antigravity Plugins UI." -ForegroundColor Yellow
