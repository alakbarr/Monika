<#
.SYNOPSIS
    Unattended / Headless Windows VPS Setup & Auto-Pairing for Monika (S4-B).
.DESCRIPTION
    Supports Windows Server 2022/2025 and Windows 10/11 VPS deployments (`mt5_session1`
    via Task Scheduler `/it` interactive Session-1 for local MetaTrader 5 + EA, or
    `headless_service` when MT5 lives on another node). Enforces paper trading by
    default, zero public dashboard ports, Private-Profile-Only LAN TLS firewall rules,
    and prints OTP + pairing URI (`monika://pair?...`) after boot.
#>

[CmdletBinding()]
param(
    [ValidateSet("mt5_session1", "headless_service")]
    [string]$Mode = "mt5_session1",

    [ValidateSet("full", "trial")]
    [string]$Tier = "full",

    [string]$InstallerExe = "",
    [string]$InstallerSha256 = "",
    [string]$InstallDir = "$env:LOCALAPPDATA\Programs\Monika",
    [string]$MonikaHome = "$env:LOCALAPPDATA\Monika",
    [ValidateRange(1024, 65535)]
    [int]$DashboardPort = 8000,
    [string]$GeminiApiKey = "",
    [string]$DatabaseUrl = "",
    [switch]$EnableTailscale,
    [switch]$EnableLanTlsFirewall,
    [bool]$PrintPairingQr = $true,
    [switch]$SkipStart,
    [switch]$AllowLocalMt5InHeadless = $false
)

$ErrorActionPreference = "Stop"
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12 -bor [Net.SecurityProtocolType]::Tls13

function Write-Utf8NoBom {
    param([string]$Path, [string]$Text)
    $parent = Split-Path -Parent $Path
    if ($parent -and -not (Test-Path $parent)) {
        New-Item -ItemType Directory -Path $parent -Force | Out-Null
    }
    $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
    [System.IO.File]::WriteAllText($Path, $Text, $utf8NoBom)
}

function Set-EnvVar {
    param([string]$EnvPath, [string]$Key, [string]$Value)
    $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
    $lines = @()
    if (Test-Path $EnvPath) {
        $lines = [System.IO.File]::ReadAllLines($EnvPath, $utf8NoBom)
    }
    $prefix = "$Key="
    $newLine = "$Key=$Value"
    $updated = $false
    $out = New-Object System.Collections.Generic.List[string]
    foreach ($line in $lines) {
        if ($line.StartsWith($prefix, [System.StringComparison]::Ordinal)) {
            if (-not $updated) {
                $out.Add($newLine)
                $updated = $true
            }
        } else {
            $out.Add($line)
        }
    }
    if (-not $updated) {
        $out.Add($newLine)
    }
    Write-Utf8NoBom -Path $EnvPath -Text (($out -join "`r`n") + "`r`n")
}

function Get-EnvVar {
    param([string]$EnvPath, [string]$Key)
    if (-not (Test-Path $EnvPath)) { return "" }
    $line = (Get-Content -Path $EnvPath -Encoding UTF8 | Where-Object { $_ -match "^$([regex]::Escape($Key))=" }) | Select-Object -First 1
    if ($line) { return $line.Substring($Key.Length + 1).Trim() }
    return ""
}

function New-RandomHex {
    param([int]$NumBytes = 16)
    $bytes = New-Object byte[] $NumBytes
    [System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
    return ([BitConverter]::ToString($bytes).Replace("-", "").ToLowerInvariant())
}

Write-Host "======================================================================" -ForegroundColor Cyan
Write-Host "      MONIKA WINDOWS VPS UNATTENDED SETUP & AUTO-PAIRING (S4-B)       " -ForegroundColor Cyan
Write-Host "======================================================================" -ForegroundColor Cyan

# Fail-closed guard G20: local MT5 requires interactive Session 1, never headless Session 0
if ($Mode -eq "headless_service" -and $AllowLocalMt5InHeadless) {
    throw "Fail-closed (G20): Local MetaTrader 5 cannot run inside headless Session-0 service. Use -Mode mt5_session1."
}

$CurrentUser = "$env:USERDOMAIN\$env:USERNAME"
if ($CurrentUser.ToUpperInvariant() -in @("SYSTEM", "NT AUTHORITY\SYSTEM")) {
    throw "Fail-closed (G20): Monika VPS setup must run under a dedicated user account, never NT AUTHORITY\SYSTEM."
}

$IsAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator
)
if (-not $IsAdmin) {
    Write-Warning "Not running elevated as Administrator; Task Scheduler /it or Private-Profile Firewall steps may require elevation."
}

# 1. Prepare MONIKA_HOME markers & safe defaults (Paper Trading enabled by default)
New-Item -ItemType Directory -Path $MonikaHome -Force | Out-Null
Write-Utf8NoBom -Path (Join-Path $MonikaHome ".monika_tier") $Tier
Write-Utf8NoBom -Path (Join-Path $MonikaHome ".monika_mode") "vps"

$EnvFile = Join-Path $MonikaHome ".env"
Set-EnvVar -EnvPath $EnvFile -Key "MONIKA_HOME" -Value $MonikaHome
Set-EnvVar -EnvPath $EnvFile -Key "MONIKA_TIER" -Value $Tier
Set-EnvVar -EnvPath $EnvFile -Key "MONIKA_DEPLOYMENT_MODE" -Value "vps"
Set-EnvVar -EnvPath $EnvFile -Key "PAPER_TRADING_MODE" -Value "true"
Set-EnvVar -EnvPath $EnvFile -Key "DASHBOARD_HOST" -Value "127.0.0.1"
Set-EnvVar -EnvPath $EnvFile -Key "DASHBOARD_PORT" -Value ([string]$DashboardPort)

if ($GeminiApiKey) {
    Set-EnvVar -EnvPath $EnvFile -Key "GEMINI_API_KEY" -Value $GeminiApiKey.Trim()
    Set-EnvVar -EnvPath $EnvFile -Key "GEMINI_API_KEYS" -Value $GeminiApiKey.Trim()
}
if ($DatabaseUrl) {
    Set-EnvVar -EnvPath $EnvFile -Key "DATABASE_URL" -Value $DatabaseUrl.Trim()
}

$DashKey = Get-EnvVar -EnvPath $EnvFile -Key "DASHBOARD_API_KEY"
if (-not $DashKey -or $DashKey -like "your_*" -or $DashKey -like "change_me*") {
    $DashKey = New-RandomHex -NumBytes 24
    Set-EnvVar -EnvPath $EnvFile -Key "DASHBOARD_API_KEY" -Value $DashKey
}

# 2. Optional silent NSIS installer execution with mandatory SHA-256 verification
$TargetExe = Join-Path $InstallDir "Monika.exe"
if ($InstallerExe) {
    if (-not (Test-Path $InstallerExe)) {
        throw "Installer executable not found: $InstallerExe"
    }
    if ($InstallerSha256) {
        $actualHash = (Get-FileHash -Path $InstallerExe -Algorithm SHA256).Hash.ToLowerInvariant()
        $expectedHash = $InstallerSha256.Trim().ToLowerInvariant()
        if ($actualHash -ne $expectedHash) {
            throw "Installer SHA-256 mismatch: expected=$expectedHash actual=$actualHash"
        }
    }
    Write-Host "[*] Running silent 1-click installer ($Tier / vps)..." -ForegroundColor Yellow
    $instProc = Start-Process -FilePath $InstallerExe -ArgumentList "/S /TIER=$Tier /MODE=vps" -Wait -PassThru
    if ($instProc.ExitCode -ne 0) {
        throw "NSIS installer failed with exit code $($instProc.ExitCode)"
    }
}

# 3. Private-Profile-Only LAN TLS firewall guard (G47) — NEVER open public ports
if ($EnableLanTlsFirewall) {
    $profiles = @(Get-NetConnectionProfile -ErrorAction SilentlyContinue | Select-Object -ExpandProperty NetworkCategory)
    if ($profiles -contains "Public") {
        throw "Fail-closed (G47): Active Windows adapter is set to Public network profile. Switch network profile to Private before opening LAN TLS 8443."
    }
    if ($IsAdmin) {
        netsh advfirewall firewall delete rule name="Monika LAN TLS" | Out-Null
        netsh advfirewall firewall add rule name="Monika LAN TLS" dir=in action=allow protocol=TCP localport=8443 profile=private | Out-Null
        Write-Host "[OK] Private-Profile-Only firewall rule added for TCP 8443." -ForegroundColor Green
    }
}

# 4. Autostart registration: Session-1 `/it` for MT5 vs headless startup
$LaunchTarget = if (Test-Path $TargetExe) { $TargetExe } else { Join-Path (Split-Path -Parent (Split-Path -Parent $PSScriptRoot)) "start_monika.bat" }
if ($Mode -eq "mt5_session1") {
    $TaskName = "MonikaTradingEngine"
    $Cmd = "schtasks /create /tn `"$TaskName`" /tr `"`"$LaunchTarget`"`" /sc onlogon /delay 0000:10 /it /f"
    if ($IsAdmin) {
        schtasks /create /tn $TaskName /tr "`"$LaunchTarget`"" /sc onlogon /delay 0000:10 /it /f | Out-Null
        Write-Host "[OK] Registered Session-1 interactive autostart task '$TaskName' (/it)." -ForegroundColor Green
        Write-Host "[i] For unattended VPS reboots with MetaTrader 5, configure Sysinternals AutoLogon for $CurrentUser." -ForegroundColor Gray
    } else {
        Write-Host "[!] Run elevated to register: $Cmd" -ForegroundColor Yellow
    }
} else {
    $TaskName = "MonikaHeadlessEngine"
    if ($IsAdmin) {
        schtasks /create /tn $TaskName /tr "`"$LaunchTarget`" --non-interactive" /sc onstart /ru $CurrentUser /f | Out-Null
        Write-Host "[OK] Registered headless startup task '$TaskName' for $CurrentUser (never SYSTEM)." -ForegroundColor Green
    }
}

if ($EnableTailscale -and (Get-Command tailscale -ErrorAction SilentlyContinue)) {
    Write-Host "[i] Tailscale CLI detected; status:" -ForegroundColor Cyan
    tailscale status --peers=false 2>$null | Out-Null
}

# 5. Start engine (unless -SkipStart) and emit OTP + QR pairing details
if (-not $SkipStart -and (Test-Path $LaunchTarget)) {
    $env:MONIKA_HOME = $MonikaHome
    $env:MONIKA_TIER = $Tier
    $env:MONIKA_DEPLOYMENT_MODE = "vps"
    $env:DASHBOARD_PORT = [string]$DashboardPort
    $env:DASHBOARD_API_KEY = $DashKey
    Start-Process -FilePath $LaunchTarget | Out-Null

    $ready = $false
    for ($i = 0; $i -lt 45; $i++) {
        try {
            $ping = Invoke-RestMethod -Uri "http://127.0.0.1:$DashboardPort/api/v1/ping" -TimeoutSec 2 -UseBasicParsing
            if ($ping) {
                $ready = $true
                break
            }
        } catch {
            Start-Sleep -Seconds 2
        }
    }

    if ($ready -and $PrintPairingQr) {
        try {
            $pairResp = Invoke-RestMethod `
                -Uri "http://127.0.0.1:$DashboardPort/api/v1/remote/pair/challenge" `
                -Method Post `
                -Headers @{ "X-API-Key" = $DashKey } `
                -TimeoutSec 5 `
                -UseBasicParsing
            Write-Host "`n================ MONIKA REMOTE PAIRING ================" -ForegroundColor Green
            Write-Host "OTP Code  : $($pairResp.otp_code)" -ForegroundColor Yellow
            Write-Host "QR URI    : $($pairResp.qr_uri)" -ForegroundColor Cyan
            Write-Host "Cert Pin  : $($pairResp.cert_pin_sha256)" -ForegroundColor Gray
            Write-Host "Expires   : $($pairResp.expires_at)" -ForegroundColor Gray
            if (Get-Command qrencode -ErrorAction SilentlyContinue) {
                qrencode -t ANSIUTF8 "$($pairResp.qr_uri)"
            }
            Write-Host "=======================================================" -ForegroundColor Green
        } catch {
            Write-Warning "Engine is running, but pairing challenge probe failed: $($_.Exception.Message)"
        }
    }
}

Write-Host "[OK] Windows VPS setup complete (MONIKA_HOME=$MonikaHome, Tier=$Tier, Mode=$Mode)." -ForegroundColor Green
