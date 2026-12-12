<#
.SYNOPSIS
Deterministic local Android APK builder & signer for Monika Remote Companion.
Builds frontend/dist, syncs & audits the hardened Android overlay, signs the
release APK using either an explicit keystore or an auto-generated local dev
keystore under %LOCALAPPDATA%\Monika, and verifies the final APK signature.
#>

[CmdletBinding()]
param(
    [switch]$Universal,
    [switch]$SkipFrontendBuild,
    [string]$KeystorePath = "",
    [string]$KeyAlias = "monika-dev",
    [string]$KeystorePassword = "monika-local-dev-keystore"
)

$ErrorActionPreference = "Stop"
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
$TauriDir = Join-Path $RepoRoot "apps\monika-native\src-tauri"
$AndroidDir = Join-Path $TauriDir "gen\android"
$KeystoreProps = Join-Path $AndroidDir "keystore.properties"
$PythonExe = Join-Path $RepoRoot "venv\Scripts\python.exe"
if (-not (Test-Path $PythonExe)) {
    $PythonExe = "python"
}

if (-not $env:ANDROID_HOME -and (Test-Path "D:\Android\Sdk")) {
    $env:ANDROID_HOME = "D:\Android\Sdk"
}
if (-not $env:NDK_HOME -and $env:ANDROID_HOME) {
    $ndkCand = Get-ChildItem (Join-Path $env:ANDROID_HOME "ndk") -Directory -ErrorAction SilentlyContinue | Sort-Object Name -Descending | Select-Object -First 1
    if ($ndkCand) {
        $env:NDK_HOME = $ndkCand.FullName
    }
}

if (-not $SkipFrontendBuild) {
    Write-Host "[1/4] Building frontend/dist..." -ForegroundColor Cyan
    Push-Location (Join-Path $RepoRoot "frontend")
    try {
        npm run build
        if ($LASTEXITCODE -ne 0) { throw "Frontend build failed ($LASTEXITCODE)" }
    } finally {
        Pop-Location
    }
}

Write-Host "[2/4] Syncing & auditing hardened Android overlay..." -ForegroundColor Cyan
& $PythonExe (Join-Path $PSScriptRoot "prepare_android_project.py") --sync-after-init
if ($LASTEXITCODE -ne 0) { throw "prepare_android_project.py --sync-after-init failed" }

if ([string]::IsNullOrWhiteSpace($KeystorePath)) {
    $KeystorePath = Join-Path $env:LOCALAPPDATA "Monika\monika-android-dev.keystore"
}
$ksParent = Split-Path -Parent $KeystorePath
if (-not (Test-Path $ksParent)) {
    New-Item -ItemType Directory -Force -Path $ksParent | Out-Null
}
if (-not (Test-Path $KeystorePath)) {
    Write-Host "[*] Generating local Android sideload keystore at $KeystorePath..." -ForegroundColor Yellow
    $keytool = if ($env:JAVA_HOME) { Join-Path $env:JAVA_HOME "bin\keytool.exe" } else { "keytool" }
    & $keytool -genkeypair -v -keystore $KeystorePath -alias $KeyAlias `
        -keyalg RSA -keysize 2048 -validity 3650 `
        -storepass $KeystorePassword -keypass $KeystorePassword `
        -dname "CN=Monika Local Dev, O=Monika Trading, C=ID"
    if ($LASTEXITCODE -ne 0) { throw "keytool failed generating dev keystore" }
}

$ksNorm = $KeystorePath.Replace("\", "/")
$propsBody = @(
    "storeFile=$ksNorm"
    "storePassword=$KeystorePassword"
    "keyAlias=$KeyAlias"
    "keyPassword=$KeystorePassword"
) -join "`n"

try {
    [System.IO.File]::WriteAllText($KeystoreProps, $propsBody + "`n", [System.Text.UTF8Encoding]::new($false))

    Write-Host "[3/4] Building signed Android release APK..." -ForegroundColor Cyan
    $targetArgs = if ($Universal) { @("--target", "aarch64", "--target", "armv7") } else { @("--target", "aarch64") }
    Push-Location $TauriDir
    try {
        cargo tauri android build --apk @targetArgs
        if ($LASTEXITCODE -ne 0) { throw "cargo tauri android build failed ($LASTEXITCODE)" }
    } finally {
        Pop-Location
    }

    $apkOutDir = Join-Path $AndroidDir "app\build\outputs\apk"
    $apkFile = Get-ChildItem $apkOutDir -Recurse -Filter "*.apk" | Sort-Object LastWriteTime -Descending | Select-Object -First 1
    if (-not $apkFile) {
        throw "No APK found under $apkOutDir"
    }

    $destApk = Join-Path $RepoRoot "apps\monika-native\Monika-Remote-signed.apk"
    Copy-Item -Path $apkFile.FullName -Destination $destApk -Force

    Write-Host "[4/4] Verifying APK signature..." -ForegroundColor Cyan
    $apksigner = Get-ChildItem (Join-Path $env:ANDROID_HOME "build-tools") -Recurse -Filter "apksigner.bat" -ErrorAction SilentlyContinue | Sort-Object FullName -Descending | Select-Object -First 1
    if ($apksigner) {
        & $apksigner.FullName verify --verbose $destApk | Select-Object -First 15
        if ($LASTEXITCODE -ne 0) { throw "apksigner verification failed!" }
    }
    $hash = (Get-FileHash -Path $destApk -Algorithm SHA256).Hash.ToLowerInvariant()
    $sizeMb = [Math]::Round($apkFile.Length / 1MB, 2)
    Write-Host "[OK] Signed Android APK ready: $destApk ($sizeMb MB, sha256=$hash)" -ForegroundColor Green
} finally {
    if (Test-Path $KeystoreProps) {
        Remove-Item $KeystoreProps -Force -ErrorAction SilentlyContinue
    }
}
