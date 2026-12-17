#!/usr/bin/env bash
# ==============================================================================
# Isolated CI & Unit Test Runner for Monika Trading Agent (POSIX / Linux / VPS)
# Strips live credentials and enforces sandboxed local environment for pytest
# ==============================================================================
set -euo pipefail

export ENVIRONMENT=testing
export DATABASE_URL="sqlite+aiosqlite:///:memory:"
export MT5_ACCOUNT=""
export MT5_PASSWORD=""
export MT5_SERVER=""
export TELEGRAM_BOT_TOKEN=""
export TELEGRAM_ADMIN_CHAT_ID=""
export PYTHONPATH="src:${PYTHONPATH:-}"
export PYTHONIOENCODING=utf-8

if [ -x "venv/bin/python" ]; then
    PYTHON_BIN="venv/bin/python"
elif command -v python3 >/dev/null 2>&1; then
    PYTHON_BIN="python3"
else
    PYTHON_BIN="python"
fi

EXTRA_XDIST=()
HAS_N_FLAG=0
for arg in "$@"; do
    case "$arg" in
        -n|-n*) HAS_N_FLAG=1 ;;
    esac
done
if [ "$HAS_N_FLAG" -eq 0 ]; then
    EXTRA_XDIST=(-n auto --dist worksteal)
fi

echo "[TestRunner] Running test suite in isolated hermetic environment..."
"$PYTHON_BIN" -m pytest tests -m "not live and not network" "${EXTRA_XDIST[@]}" "$@"
