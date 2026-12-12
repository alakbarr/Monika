<#
.SYNOPSIS
Deterministic local Windows NSIS installer builder & runtime verifier for Monika.
Builds frontend/dist, ensures monika_core_rs.dll is fresh, stages & verifies the
lean Python + PostgreSQL 16 + pgvector runtime (including strict `python -I`
isolated import checks), and compiles the NSIS setup executable.
#>

[CmdletBinding()]
param(
    [ValidateSet("full", "trial", "remote_only")]
    [string]$Mode = "full",
    [switch]$SkipFrontendBuild,
    [switch]$SkipRuntimeStage,
    [string]$PythonArchive = "",
    [string]$PgArchive = "",
    [string]$PgVectorDir = "",
    [string]$VcRedistPath = ""
)

$ErrorActionPreference = "Stop"
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
$TauriDir = Join-Path $RepoRoot "apps\monika-native\src-tauri"
$RuntimeDir = Join-Path $TauriDir "runtime"
$PythonExe = Join-Path $RepoRoot "venv\Scripts\python.exe"
if (-not (Test-Path $PythonExe)) {
    $PythonExe = "python"
}

if (-not $SkipFrontendBuild) {
    Write-Host "[1/5] Building frontend/dist..." -ForegroundColor Cyan
    Push-Location (Join-Path $RepoRoot "frontend")
    try {
        npm run build
        if ($LASTEXITCODE -ne 0) { throw "Frontend build failed ($LASTEXITCODE)" }
    } finally {
        Pop-Location
    }
}

$RustDll = Join-Path $RepoRoot "src\monika\core\native\monika_core_rs.dll"
if (-not (Test-Path $RustDll)) {
    Write-Host "[2/5] Building monika_core_rs.dll..." -ForegroundColor Cyan
    Push-Location (Join-Path $RepoRoot "src\monika\core\native\monika_core_rs")
    try {
        cargo build --release --offline
        if ($LASTEXITCODE -ne 0) { throw "Rust kernel build failed ($LASTEXITCODE)" }
        Copy-Item "target\release\monika_core_rs.dll" $RustDll -Force
    } finally {
        Pop-Location
    }
} else {
    Write-Host "[2/5] Using existing monika_core_rs.dll..." -ForegroundColor Cyan
}

$BundleCfg = Join-Path $TauriDir "tauri.bundle.local.json"
if (-not $SkipRuntimeStage) {
    Write-Host "[3/5] Staging & verifying runtime bundle ($Mode)..." -ForegroundColor Cyan
    $builderScript = Join-Path $PSScriptRoot "build_runtime_bundle.py"
    $argsList = @($builderScript, "--mode", $Mode, "--output-dir", $RuntimeDir, "--size-budget-mb", "1500", "--write-tauri-config", $BundleCfg)
    if ($PythonArchive) { $argsList += @("--python-archive", $PythonArchive) }
    if ($PgArchive) { $argsList += @("--pg-archive", $PgArchive) }
    if ($PgVectorDir) { $argsList += @("--pgvector-dir", $PgVectorDir) }
    if ($VcRedistPath) { $argsList += @("--vcredist-path", $VcRedistPath) }
    & $PythonExe @argsList
    if ($LASTEXITCODE -ne 0) { throw "build_runtime_bundle.py failed ($LASTEXITCODE)" }
} else {
    Write-Host "[3/5] Verifying pre-staged runtime bundle..." -ForegroundColor Cyan
    & $PythonExe (Join-Path $PSScriptRoot "build_runtime_bundle.py") --output-dir $RuntimeDir --verify-only --verify-imports
    if ($LASTEXITCODE -ne 0) { throw "Runtime verification failed ($LASTEXITCODE)" }
    $includeRt = ($Mode -ne "remote_only")
    $resJson = if ($includeRt) { '["runtime/**/*"]' } else { '[]' }
    [System.IO.File]::WriteAllText($BundleCfg, "{`"bundle`":{`"resources`":$resJson}}", [System.Text.UTF8Encoding]::new($false))
}

$OverlayPath = Join-Path $TauriDir "tauri.local.build.json"
$resJsonOverlay = if ($Mode -eq "remote_only") { '[]' } else { '["runtime/**/*"]' }
$prodName = if ($Mode -eq "remote_only") { "Monika Remote" } else { "Monika" }
$overlayJson = @"
{
  "productName": "$prodName",
  "bundle": {
    "resources": $resJsonOverlay,
    "createUpdaterArtifacts": false
  }
}
"@
[System.IO.File]::WriteAllText($OverlayPath, $overlayJson, [System.Text.UTF8Encoding]::new($false))

try {
    Write-Host "[4/5] Running Rust unit & config contract tests..." -ForegroundColor Cyan
    Push-Location $TauriDir
    try {
        cargo test --quiet
        if ($LASTEXITCODE -ne 0) { throw "cargo test failed ($LASTEXITCODE)" }
    } finally {
        Pop-Location
    }

    $NsisDir = Join-Path $TauriDir "target\release\bundle\nsis"
    if (Test-Path $NsisDir) { Remove-Item -Recurse -Force $NsisDir }

    Write-Host "[5/5] Building NSIS installer..." -ForegroundColor Cyan
    Push-Location $TauriDir
    try {
        cargo tauri build --bundles nsis --config $OverlayPath
        if ($LASTEXITCODE -ne 0) { throw "cargo tauri build failed ($LASTEXITCODE)" }
    } finally {
        Pop-Location
    }

    $setupExe = Get-ChildItem $NsisDir -Filter "*-setup.exe" | Select-Object -First 1
    if (-not $setupExe) { throw "NSIS setup executable not produced in $NsisDir" }
    $hash = (Get-FileHash -Path $setupExe.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
    $sizeMb = [Math]::Round($setupExe.Length / 1MB, 2)
    Write-Host "[OK] Installer ready: $($setupExe.FullName) ($sizeMb MB, sha256=$hash)" -ForegroundColor Green
} finally {
    if (Test-Path $OverlayPath) { Remove-Item $OverlayPath -Force -ErrorAction SilentlyContinue }
    if (Test-Path $BundleCfg) { Remove-Item $BundleCfg -Force -ErrorAction SilentlyContinue }
}
