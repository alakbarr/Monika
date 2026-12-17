@echo off
REM ==============================================================================
REM Isolated CI & Unit Test Runner for Monika Trading Agent
REM Strips live credentials and enforces sandboxed local environment for pytest
REM ==============================================================================

setlocal

set ENVIRONMENT=testing
set DATABASE_URL=sqlite+aiosqlite:///:memory:
set MT5_ACCOUNT=
set MT5_PASSWORD=
set MT5_SERVER=
set TELEGRAM_BOT_TOKEN=
set TELEGRAM_ADMIN_CHAT_ID=

set PYTHONIOENCODING=utf-8
set PYTHONPATH=src;%PYTHONPATH%

echo [TestRunner] Running test suite in isolated hermetic environment...
if exist venv\Scripts\python.exe (
    venv\Scripts\python.exe -m pytest tests -m "not live and not network" %*
) else (
    python -m pytest tests -m "not live and not network" %*
)

endlocal
