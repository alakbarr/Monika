@echo off
title Monika Trading Agent Launcher
setlocal enabledelayedexpansion

:: ============================================================
::   MONIKA - Autonomous MT5 Trading Agent (One-Click Launcher)
:: ============================================================

set "ROOT_DIR=%~dp0"
if "%ROOT_DIR:~-1%"=="\" set "ROOT_DIR=%ROOT_DIR:~0,-1%"
cd /d "%ROOT_DIR%"

set "VENV_DIR=%ROOT_DIR%\venv"
if not exist "%VENV_DIR%\Scripts\python.exe" if exist "%ROOT_DIR%\.venv\Scripts\python.exe" set "VENV_DIR=%ROOT_DIR%\.venv"
set "PYTHON_EXE=%VENV_DIR%\Scripts\python.exe"

echo ============================================================
echo   MONIKA - Autonomous MT5 Quantitative Trading Agent
echo ============================================================
echo.

:: ── 1. Verify System Python (Python >= 3.14 required) ────────
set "SYS_PYTHON="
python --version >nul 2>&1
if %ERRORLEVEL% equ 0 set "SYS_PYTHON=python"
if not defined SYS_PYTHON (
    py -3 --version >nul 2>&1
    if %ERRORLEVEL% equ 0 set "SYS_PYTHON=py -3"
)

if defined SYS_PYTHON goto :python_found

echo [!] Python is not found in your system PATH.
where winget >nul 2>&1
if %ERRORLEVEL% neq 0 goto :powershell_python

echo [*] Windows Package Manager (winget) detected.
set "INSTALL_PY=y"
set /p INSTALL_PY="Install Python 3.14 automatically via winget? (y/n) [default: y]: "
if /i "!INSTALL_PY!"=="y" (
    echo [*] Downloading and installing Python 3.14...
    winget install -e --id Python.Python.3.14 --scope user
    echo.
    echo [OK] Python installed successfully. Please restart this launcher.
    pause
    exit /b 0
)

:powershell_python
echo [*] Downloading and installing Python 3.14 automatically via PowerShell...
powershell -NoProfile -ExecutionPolicy Bypass -Command "$ErrorActionPreference = 'Stop'; [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12; $installer = Join-Path $env:TEMP 'python-3.14.0-amd64.exe'; Write-Host '[*] Fetching Python 3.14 installer from python.org...'; try { Invoke-WebRequest -Uri 'https://www.python.org/ftp/python/3.14.0/python-3.14.0-amd64.exe' -OutFile $installer -UseBasicParsing; if (Test-Path $installer) { Write-Host '[*] Installing Python 3.14 silently...'; $proc = Start-Process -FilePath $installer -ArgumentList '/quiet InstallAllUsers=1 PrependPath=1' -Wait -PassThru; Remove-Item $installer -Force -ErrorAction SilentlyContinue; if ($proc.ExitCode -eq 0) { Write-Host '[OK] Python 3.14 installation completed!'; exit 0 } else { exit $proc.ExitCode } } } catch { Write-Host ('[ERROR] ' + $_.Exception.Message); exit 1 }"
if %ERRORLEVEL% equ 0 (
    echo.
    echo [OK] Python 3.14 installed successfully. Please restart this launcher.
    pause
    exit /b 0
)

:manual_python
echo [ERROR] Please install Python 3.14+ from https://www.python.org/downloads/
echo Remember to check "Add Python to PATH" during installation.
pause
exit /b 1

:python_found

for /f "tokens=2 delims= " %%v in ('!SYS_PYTHON! --version 2^>^&1') do set "PY_VER=%%v"
!SYS_PYTHON! -c "import sys; sys.exit(0 if sys.version_info >= (3, 14) else 1)" >nul 2>&1
if %ERRORLEVEL% neq 0 (
    echo [ERROR] Python 3.14+ is required, but detected: !PY_VER!
    if /i not "%~1"=="--non-interactive" if /i not "%~1"=="run" pause
    exit /b 1
)
echo [OK] System Python detected: !SYS_PYTHON! (!PY_VER!)

:: ── 2. Setup Virtual Environment & Install Dependencies ──────
if not exist "%PYTHON_EXE%" (
    echo.
    echo [*] [1/3] Creating virtual environment at venv...
    !SYS_PYTHON! -m venv "%VENV_DIR%"
    if %ERRORLEVEL% neq 0 (
        echo [ERROR] Failed to create virtual environment.
        pause
        exit /b 1
    )
    echo [OK] Virtual environment created.

    echo [*] [2/3] Installing dependencies - this takes 1-2 minutes on first run...
    "%VENV_DIR%\Scripts\python.exe" -m pip install --upgrade pip >nul 2>&1
    "%VENV_DIR%\Scripts\pip.exe" install -r "%ROOT_DIR%\requirements.txt"
    if %ERRORLEVEL% neq 0 (
        echo [WARN] Some dependencies encountered warnings. Continuing to pre-flight checks...
    ) else (
        echo [OK] All dependencies installed successfully.
    )
) else (
    echo [OK] Python virtual environment ready.
)

:: ── 3. Check Setup Configuration (.env) ──────────────────────
if /i "%~1"=="setup" (
    shift
    goto :force_setup
)
if /i "%~1"=="--setup" (
    shift
    goto :force_setup
)

set "ENV_EXISTS=0"
if exist "%ROOT_DIR%\.env" set "ENV_EXISTS=1"

if "!ENV_EXISTS!"=="0" goto :run_initial_setup
goto :tier_selection

:run_initial_setup
echo.
echo [*] [3/3] Monika is not yet configured.
echo [*] Launching Interactive Setup Wizard...
echo.

:force_setup
pushd "%ROOT_DIR%"
set "PYTHONPATH=%ROOT_DIR%\src"
"%PYTHON_EXE%" -m monika.interfaces.cli.main setup
set "SETUP_ERR=%ERRORLEVEL%"
if %SETUP_ERR% neq 0 (
    echo.
    echo [ERROR] Setup wizard did not finish. Run start_monika.bat again when ready.
    popd
    pause
    exit /b 1
)

echo.
echo [*] Running automated system health verification: Doctor --fix...
"%PYTHON_EXE%" -m monika.interfaces.cli.main doctor --fix
popd
echo.
echo [OK] Setup and system verification completed successfully!
echo.

:tier_selection
:: ── 4. Detect or Select Installation Tier (Trial vs Full) ────
set "CURRENT_TIER="
if exist "%ROOT_DIR%\.monika_tier" set /p CURRENT_TIER=<"%ROOT_DIR%\.monika_tier"
if defined CURRENT_TIER set "CURRENT_TIER=!CURRENT_TIER: =!"
if not defined CURRENT_TIER set "CURRENT_TIER=trial"

set "NON_INTERACTIVE=0"
if /i "%~1"=="run" (
    set "NON_INTERACTIVE=1"
    shift
    goto :apply_tier
)
if /i "%~1"=="--daemon" (
    set "NON_INTERACTIVE=1"
    shift
    goto :apply_tier
)
if /i "%~1"=="--non-interactive" (
    set "NON_INTERACTIVE=1"
    shift
    goto :apply_tier
)

if /i "%~1"=="full" (
    set "CURRENT_TIER=full"
    shift
)
if /i "%~1"=="trial" (
    set "CURRENT_TIER=trial"
    shift
)

if /i "!CURRENT_TIER!"=="full" goto :apply_tier

echo.
echo ============================================================
echo   MONIKA PACKAGE SELECTION / RUNNING TIER:
echo ============================================================
echo   1. [1] Continue with Trial Package [Active Default - auto-continue in 10s]
echo          - Paper Trading + SQLite + CLI / Telegram
echo   2. [2] Switch to Full Package (Upgrade)
echo          - PostgreSQL + React Web Dashboard + Antigravity ACP / Multi-Provider
echo   3. [S] Re-run Guided Setup Wizard
echo   4. [Q] Quit
echo ============================================================
set "TIER_CHOICE=1"
%SystemRoot%\System32\choice.exe /c 12SQ /n /t 10 /d 1 /m "Select an option [1/2/S/Q, auto-continue Trial in 10s, default: 1]: " 2>nul
set "CHOICE_ERR=!ERRORLEVEL!"
if !CHOICE_ERR! equ 1 set "TIER_CHOICE=1"
if !CHOICE_ERR! equ 2 set "TIER_CHOICE=2"
if !CHOICE_ERR! equ 3 set "TIER_CHOICE=s"
if !CHOICE_ERR! equ 4 set "TIER_CHOICE=q"
if !CHOICE_ERR! equ 0 (
    set /p TIER_CHOICE="Select an option [1/2/S/Q, default: 1]: "
) else if !CHOICE_ERR! geq 255 (
    set /p TIER_CHOICE="Select an option [1/2/S/Q, default: 1]: "
)
if not defined TIER_CHOICE set "TIER_CHOICE=1"

set "TIER_KEY=!TIER_CHOICE:~0,1!"

if /i "!TIER_KEY!"=="q" (
    echo [*] Exiting Monika launcher.
    exit /b 0
)
if /i "!TIER_KEY!"=="s" (
    goto :force_setup
)
if "!TIER_KEY!"=="2" (
    set "CURRENT_TIER=full"
) else if /i "!TIER_KEY!"=="f" (
    set "CURRENT_TIER=full"
) else (
    set "CURRENT_TIER=trial"
)

:apply_tier
echo !CURRENT_TIER!>"%ROOT_DIR%\.monika_tier"

echo.
set "MONIKA_TIER=!CURRENT_TIER!"
if /i "!CURRENT_TIER!"=="trial" (
    echo [*] Active Package Tier: Trial Package
    echo [*] Engine: Zero-Config SQLite + Paper Trading Simulation.
    echo [*] Control: Interactive CLI + Telegram Alerts.
    echo [*] Note: Upgrade anytime to Full Package via: python -m monika.interfaces.cli.main upgrade
) else (
    echo [*] Active Package Tier: Full Package
    echo [*] Engine: Enterprise PostgreSQL + Antigravity ACP / Multi-Provider + Web Dashboard.
    if "!NON_INTERACTIVE!"=="0" (
        start "" cmd /c "%SystemRoot%\System32\timeout.exe /t 3 >nul 2>&1 && start http://localhost:8000"
    )
)
echo.

:: ── 5. Run Monika Trading Agent ──────────────────────────────
pushd "%ROOT_DIR%"
set "PYTHONPATH=%ROOT_DIR%\src"

:run_loop
"%PYTHON_EXE%" -m monika.interfaces.cli.main run %*
set "EXIT_CODE=%ERRORLEVEL%"

set "DATA_DIR=%ROOT_DIR%\data"
if defined MONIKA_HOME set "DATA_DIR=%MONIKA_HOME%\data"
if defined MONIKA_DATA_DIR set "DATA_DIR=%MONIKA_DATA_DIR%"

if exist "%DATA_DIR%\clean_shutdown.flag" (
    del "%DATA_DIR%\clean_shutdown.flag" 2>nul
    echo.
    echo [*] Monika agent has shut down gracefully.
    popd
    if "!NON_INTERACTIVE!"=="0" pause
    exit /b 0
)

if %EXIT_CODE% equ 0 (
    echo.
    echo [*] Monika agent execution ended successfully.
    popd
    if "!NON_INTERACTIVE!"=="0" pause
    exit /b 0
)

if %EXIT_CODE% equ 2 (
    echo.
    echo ============================================================
    echo [*] Emergency restart requested (exit code 2).
    echo [*] Automatically restarting Monika trading daemon in 5 seconds...
    echo ============================================================
    %SystemRoot%\System32\timeout.exe /t 5 >nul 2>&1 || ping 127.0.0.1 -n 6 >nul 2>&1
    goto :run_loop
)

if "%MONIKA_AUTO_RESTART%"=="1" (
    echo.
    echo ============================================================
    echo [*] MONIKA_AUTO_RESTART=1 active.
    echo [*] Automatically restarting Monika trading daemon in 5 seconds...
    echo ============================================================
    %SystemRoot%\System32\timeout.exe /t 5 >nul 2>&1 || ping 127.0.0.1 -n 6 >nul 2>&1
    goto :run_loop
)

if "!NON_INTERACTIVE!"=="1" (
    echo.
    echo [!] Monika agent exited with code %EXIT_CODE% in non-interactive mode. Exiting.
    popd
    exit /b %EXIT_CODE%
)

echo.
echo ============================================================
echo [!] Monika agent exited with code %EXIT_CODE%.
echo ============================================================
echo   [R] Retry running Monika (Default - auto-restart in 15s)
echo   [D] Run Doctor diagnostics and auto-repair (doctor --fix)
echo   [S] Run Setup Wizard to reconfigure settings
echo   [T] Switch Package Tier (Trial ^<--^> Full)
echo   [Q] Quit
echo ============================================================
set "ERR_CHOICE=r"
%SystemRoot%\System32\choice.exe /c RDSTQ /n /t 15 /d R /m "Select an action [R/D/S/T/Q, auto-retry in 15s, default: R]: " 2>nul
if %ERRORLEVEL% equ 1 set "ERR_CHOICE=r"
if %ERRORLEVEL% equ 2 set "ERR_CHOICE=d"
if %ERRORLEVEL% equ 3 set "ERR_CHOICE=s"
if %ERRORLEVEL% equ 4 set "ERR_CHOICE=t"
if %ERRORLEVEL% equ 5 set "ERR_CHOICE=q"
if %ERRORLEVEL% equ 0 (
    set /p ERR_CHOICE="Select an action [R=Retry / D=Doctor / S=Setup / T=Switch Tier / Q=Quit, default: R]: "
)

if /i "!ERR_CHOICE!"=="d" (
    echo.
    echo [*] Running Monika Doctor diagnostics and auto-repair...
    "%PYTHON_EXE%" -m monika.interfaces.cli.main doctor --fix
    echo.
    echo [*] Press any key to retry running Monika...
    pause >nul
    goto :run_loop
)

if /i "!ERR_CHOICE!"=="s" (
    "%PYTHON_EXE%" -m monika.interfaces.cli.main setup
    goto :run_loop
)

if /i "!ERR_CHOICE!"=="t" (
    if /i "!CURRENT_TIER!"=="trial" (
        set "CURRENT_TIER=full"
        set "MONIKA_TIER=full"
        set "DATABASE_URL="
        set "PAPER_TRADING_MODE="
        echo full>"%ROOT_DIR%\.monika_tier"
        echo [*] Switched tier to: Full Package.
    ) else (
        set "CURRENT_TIER=trial"
        set "MONIKA_TIER=trial"
        set "DATABASE_URL=sqlite+aiosqlite:///data/monika.db"
        set "PAPER_TRADING_MODE=true"
        echo trial>"%ROOT_DIR%\.monika_tier"
        echo [*] Switched tier to: Trial Package (SQLite + Paper Trading).
    )
    goto :run_loop
)

if /i "!ERR_CHOICE!"=="q" (
    echo [*] Exiting Monika launcher.
    popd
    exit /b %EXIT_CODE%
)

:: Default: Retry
echo [*] Retrying Monika launch in 3 seconds...
%SystemRoot%\System32\timeout.exe /t 3 >nul 2>&1 || ping 127.0.0.1 -n 4 >nul 2>&1
goto :run_loop
